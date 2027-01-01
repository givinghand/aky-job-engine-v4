"""Cross-platform pure-Python synthetic job portal for automated operator E2E tests.

Binds strictly to ``127.0.0.1`` on an ephemeral port (no external network, no real personal
data, no real applications or emails). Supports:
- Synthetic session issuance and deterministic expiry (`401 session expired`)
- Job listing and detail retrieval
- Multipart in-memory Buffer PDF upload with `%PDF-` header & SHA-256 verification
- Mandatory Confirmation Gate (`AWAITING_CONFIRMATION` -> `CONFIRM-SYNTHETIC-TEST`)
- `SIM-` receipt generation (`real_application_sent: false`, `real_email_sent: false`)
- Deterministic CAPTCHA, MFA, 403 Access Denied, and Unsupported Auth stop endpoints
"""

from __future__ import annotations

import hashlib
import html
import json
import secrets
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpx

from .config import OperatorMode
from .pdf_upload import encode_multipart_form
from .workflow import PortalSubmissionRequest, PortalSubmissionResponse

CONFIRMATION_PHRASE = "CONFIRM-SYNTHETIC-TEST"


def _parse_multipart(content_type: str, raw: bytes) -> tuple[dict[str, str], dict[str, tuple[str, bytes]]]:
    marker = "boundary="
    idx = content_type.lower().find(marker)
    if idx < 0:
        raise ValueError("Missing multipart boundary")
    boundary = content_type[idx + len(marker) :].split(";", 1)[0].strip().strip('"')
    sep = ("--" + boundary).encode("ascii")

    fields: dict[str, str] = {}
    files: dict[str, tuple[str, bytes]] = {}

    pos = raw.find(sep)
    while pos != -1:
        pos += len(sep)
        if raw[pos : pos + 2] == b"--":
            break
        if raw[pos : pos + 2] == b"\r\n":
            pos += 2
        nxt = raw.find(sep, pos)
        if nxt == -1:
            break
        part = raw[pos:nxt]
        if part.endswith(b"\r\n"):
            part = part[:-2]
        hdr_end = part.find(b"\r\n\r\n")
        if hdr_end == -1:
            pos = nxt
            continue
        hdr_text = part[:hdr_end].decode("utf-8", errors="replace")
        body = part[hdr_end + 4 :]

        name = ""
        filename: str | None = None
        for line in hdr_text.splitlines():
            if line.lower().startswith("content-disposition:"):
                for token in line.split(";"):
                    token = token.strip()
                    if token.startswith('name="'):
                        name = token[6:-1]
                    elif token.startswith('filename="'):
                        filename = token[10:-1]
        if name:
            if filename is not None:
                files[name] = (filename, body)
            else:
                fields[name] = body.decode("utf-8", errors="replace")
        pos = nxt
    return fields, files


def _page(body: str) -> str:
    return f"<!doctype html><meta charset=utf-8><title>Synthetic portal</title>{body}"


def _form_page(state: SyntheticPortalState, job: str, *, cookie_header: str = "") -> tuple[int, str]:
    fault = state.faults.get(job, "")
    if fault == "captcha":
        return 403, _page("<h1>Verify you are human</h1><div class=h-captcha></div>")
    if fault == "expired":
        return 401, _page("<h1>Session expired</h1>")
    if fault == "cookie_auth":
        if not state.has_valid_cookie(cookie_header):
            return 401, _page("<h1>Session expired</h1><p>Please sign in via /login</p>")
    if fault == "mfa_cookie":
        if not state.has_valid_cookie(cookie_header, require_mfa=True):
            return 401, _page("<h1>Two-factor MFA verification code required</h1><p>Complete /mfa</p>")
    if fault == "closed":
        return 410, _page("<h1>This posting has closed</h1><p>No longer accepting applications.</p>")
    if fault == "external_redirect":
        return 200, _page(
            "<h1>External application portal</h1>"
            "<a data-external-ats='https://example.myworkdayjobs.com/jobs/1' href='https://example.myworkdayjobs.com/jobs/1'>"
            "Apply on Workday</a>"
        )
    if fault == "duplicate" or job in state.submitted_jobs:
        return 409, _page("<h1>You have already applied</h1><p data-code=DUPLICATE_APPLICATION>")
    rows = "".join(
        f"<label>{html.escape(q['label'])}<input name='q{i}' data-question {'required' if q.get('required', True) else ''}></label>"
        for i, q in enumerate(state.questions.get(job, []))
    )
    form_job_id = "999999" if fault == "wrong_job" else html.escape(job)
    accept_attr = " accept='.docx'" if fault == "bad_format" else " accept='.pdf,application/pdf'"
    extra_notice = (
        "<p class='gate-notice'>Recorded video interview required (HireVue) and online coding assessment required.</p>"
        if fault == "assessment"
        else ""
    )
    mutation_script = (
        "<script>"
        "document.querySelector('[name=candidate_name]').addEventListener('input', function(){"
        "  if (!document.querySelector('[name=q_dynamic]')) {"
        "    var lbl = document.createElement('label');"
        "    lbl.innerHTML = 'Unexpected dynamic relocation bonus requirement<input name=\"q_dynamic\" data-question required>';"
        "    document.querySelector('form').insertBefore(lbl, document.querySelector('button[type=submit]'));"
        "  }"
        "});"
        "</script>"
        if fault == "form_change"
        else ""
    )
    return 200, _page(
        f"<h1>Synthetic application</h1>{extra_notice}"
        f"<form data-job-id='{form_job_id}' method=post enctype=multipart/form-data action='/apply/{html.escape(job)}'>"
        "<label>Full name<input name=candidate_name data-contact required></label>"
        "<label>E-mail<input name=candidate_email type=email data-contact required></label>"
        f"<label>CV<input name=resume_pdf type=file{accept_attr} required></label>{rows}"
        f"<button type=submit>Submit</button></form>{mutation_script}"
    )


def _form_answer(state: SyntheticPortalState, job: str, content_type: str, raw: bytes) -> tuple[int, str]:
    fault = state.faults.get(job, "")
    if fault == "upload_500":
        return 500, _page("<h1>Internal portal upload error</h1>")
    try:
        fields, files = _parse_multipart(content_type, raw)
    except ValueError:
        return 400, _page("<h1>Bad form</h1>")
    filename, pdf = files.get("resume_pdf", ("", b""))
    if not pdf.startswith(b"%PDF-") or b"%%EOF" not in pdf[-1024:]:
        return 422, _page("<h1>The CV is not a PDF</h1>")
    missing = [
        i for i, q in enumerate(state.questions.get(job, [])) if q.get("required", True) and not fields.get(f"q{i}")
    ]
    if missing:
        return 422, _page("<h1>A required question has no answer</h1>")
    with state.lock:
        if job in state.submitted_jobs:
            return 409, _page("<h1>You have already applied</h1><p data-code=DUPLICATE_APPLICATION>")
        state.submitted_jobs.add(job)
        receipt = "SIM-" + secrets.token_hex(6).upper()
        sha = hashlib.sha256(pdf).hexdigest()
        state.receipts[receipt] = {
            "receipt_id": receipt,
            "job_id": job,
            "pdf_filename": filename,
            "pdf_sha256": sha,
            "answers": {k: v for k, v in fields.items() if k.startswith("q")},
            "real_application_sent": False,
        }
    if fault == "lost_answer":
        return 0, ""
    echo_sha = "0" * 64 if fault == "wrong_echo_sha" else sha
    return 200, _page(
        f"<h1>Received</h1><p id=receipt data-receipt='{receipt}' data-sha256='{echo_sha}' "
        f"data-filename='{html.escape(filename)}'>{receipt}</p>"
    )


@dataclass
class SyntheticPortalState:
    sessions: dict[str, float] = field(default_factory=dict)
    mfa_verified_sessions: set[str] = field(default_factory=set)
    drafts: dict[str, dict[str, Any]] = field(default_factory=dict)
    receipts: dict[str, dict[str, Any]] = field(default_factory=dict)
    submitted_jobs: set[str] = field(default_factory=set)
    audit_events: list[dict[str, Any]] = field(default_factory=list)
    # job -> questions of its form, and job -> synthetic fault name
    questions: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    faults: dict[str, str] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def create_session(self, ttl_seconds: float = 3600.0, *, mfa_verified: bool = False) -> str:
        token = "SYN-SESS-" + secrets.token_hex(8)
        with self.lock:
            self.sessions[token] = time.time() + ttl_seconds
            if mfa_verified:
                self.mfa_verified_sessions.add(token)
        return token

    def verify_mfa(self, token: str) -> bool:
        with self.lock:
            exp = self.sessions.get(token)
            if exp is not None and exp > time.time():
                self.mfa_verified_sessions.add(token)
                return True
        return False

    def has_valid_cookie(self, cookie_header: str, *, require_mfa: bool = False) -> bool:
        cookie_val: str | None = None
        for part in cookie_header.split(";"):
            k, _, v = part.strip().partition("=")
            if k == "aky_syn_sess":
                cookie_val = v.strip()
                break
        if not self.is_valid_session(cookie_val):
            return False
        if require_mfa:
            with self.lock:
                return cookie_val in self.mfa_verified_sessions
        return True

    def expire_session(self, token: str) -> None:
        with self.lock:
            self.sessions[token] = time.time() - 10.0

    def is_valid_session(self, token: str | None) -> bool:
        if not token:
            return False
        with self.lock:
            exp = self.sessions.get(token)
        return exp is not None and exp > time.time()


class SyntheticPortalServer:
    """Thread-safe local synthetic career portal for Linux and Windows tests."""

    def __init__(self) -> None:
        self.state = SyntheticPortalState()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def base_url(self) -> str:
        if self._server is None:
            raise RuntimeError("SyntheticPortalServer is not started")
        host_raw, port = self._server.server_address[:2]
        host = host_raw.decode("ascii") if isinstance(host_raw, bytes) else str(host_raw)
        return f"http://{host}:{port}"

    def start(self) -> str:
        if self._server is not None:
            return self.base_url

        state = self.state

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                del format, args

            def _send_json(self, code: int, payload: dict[str, Any]) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _send_page(self, code: int, page: str, *, set_cookie: str | None = None) -> None:
                raw = page.encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                if set_cookie:
                    self.send_header("Set-Cookie", set_cookie)
                self.end_headers()
                self.wfile.write(raw)

            def _check_auth(self) -> bool:
                token = self.headers.get("X-Session-Token") or ""
                if not token and self.headers.get("Authorization", "").startswith("Bearer "):
                    token = self.headers["Authorization"][7:]
                if not state.is_valid_session(token):
                    self._send_json(401, {"error": "session expired", "code": "AUTH_REQUIRED"})
                    return False
                return True

            def do_GET(self) -> None:  # noqa: N802
                if self.path == "/health":
                    self._send_json(200, {"ok": True, "mode": "SYNTHETIC_TEST_ONLY"})
                    return
                if self.path == "/api/gate/captcha":
                    self._send_json(403, {"error": "Cloudflare Turnstile / reCAPTCHA verify you are human"})
                    return
                if self.path == "/api/gate/mfa":
                    self._send_json(401, {"error": "Two-factor MFA authenticator app verification code required"})
                    return
                if self.path == "/api/gate/forbidden":
                    self._send_json(403, {"error": "Access denied by portal policy"})
                    return
                if self.path == "/api/gate/unsupported-auth":
                    self._send_json(401, {"error": "Hardware security key / Passkey WebAuthn required"})
                    return
                if self.path == "/login":
                    token = state.create_session(ttl_seconds=3600.0, mfa_verified=False)
                    self._send_page(
                        200,
                        _page("<h1>Synthetic session established</h1>"),
                        set_cookie=f"aky_syn_sess={token}; Path=/; Max-Age=3600; HttpOnly",
                    )
                    return
                if self.path == "/mfa":
                    token = state.create_session(ttl_seconds=3600.0, mfa_verified=True)
                    self._send_page(
                        200,
                        _page("<h1>Synthetic MFA completed</h1>"),
                        set_cookie=f"aky_syn_sess={token}; Path=/; Max-Age=3600; HttpOnly",
                    )
                    return
                if self.path.startswith("/apply/"):
                    code, page = _form_page(
                        state, self.path.rsplit("/", 1)[-1], cookie_header=self.headers.get("Cookie", "")
                    )
                    self._send_page(code, page)
                    return
                if self.path == "/api/jobs":
                    if not self._check_auth():
                        return
                    self._send_json(
                        200,
                        {
                            "items": [
                                {
                                    "job_code": "AKY-SYN-101",
                                    "title": "Synthetic Cloud Automation Engineer",
                                    "verify_code": "JOB-VERIFY-101-ALPHA",
                                }
                            ]
                        },
                    )
                    return
                self._send_json(404, {"error": "NOT_FOUND"})

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length) if length > 0 else b""

                if self.path == "/api/session":
                    body = json.loads(raw.decode("utf-8")) if raw else {}
                    ttl = float(body.get("ttl_seconds", 3600.0))
                    token = state.create_session(ttl_seconds=ttl)
                    self._send_json(200, {"session_token": token, "ttl_seconds": ttl})
                    return

                if self.path.startswith("/apply/"):
                    code, page = _form_answer(
                        state, self.path.rsplit("/", 1)[-1], self.headers.get("Content-Type", ""), raw
                    )
                    if code:
                        self._send_page(code, page)
                    else:  # the application is in, but the answer never arrives
                        self.close_connection = True
                    return

                if self.path == "/api/draft":
                    if not self._check_auth():
                        return
                    ctype = self.headers.get("Content-Type", "")
                    try:
                        fields, files = _parse_multipart(ctype, raw)
                    except ValueError as exc:
                        self._send_json(400, {"error": str(exc)})
                        return
                    if "resume_pdf" not in files:
                        self._send_json(400, {"error": "MISSING_RESUME_PDF"})
                        return
                    filename, pdf_bytes = files["resume_pdf"]
                    if not pdf_bytes.startswith(b"%PDF-") or b"%%EOF" not in pdf_bytes[-1024:]:
                        self._send_json(422, {"error": "INVALID_PDF"})
                        return
                    job_key = fields.get("job_id", "UNKNOWN")
                    with state.lock:
                        if job_key in state.submitted_jobs:
                            self._send_json(409, {"error": "DUPLICATE_APPLICATION"})
                            return
                        draft_id = "DRAFT-" + secrets.token_hex(5).upper()
                        sha256 = hashlib.sha256(pdf_bytes).hexdigest()
                        draft = {
                            "draft_id": draft_id,
                            "status": "AWAITING_CONFIRMATION",
                            "job_id": job_key,
                            "pdf_filename": filename,
                            "pdf_bytes": len(pdf_bytes),
                            "pdf_sha256": sha256,
                            "valid_pdf_header": True,
                        }
                        state.drafts[draft_id] = draft
                        state.audit_events.append(
                            {"event": "draft_created", "draft_id": draft_id, "pdf_sha256": sha256}
                        )
                    self._send_json(201, draft)
                    return

                if self.path.startswith("/api/confirm/"):
                    if not self._check_auth():
                        return
                    draft_id = self.path.rsplit("/", 1)[-1]
                    body = json.loads(raw.decode("utf-8")) if raw else {}
                    if body.get("gate_approved") is not True or body.get("confirm_phrase") != CONFIRMATION_PHRASE:
                        self._send_json(400, {"error": "CONFIRMATION_GATE_REQUIRED"})
                        return
                    with state.lock:
                        stored_draft = state.drafts.get(draft_id)
                        if stored_draft is None:
                            self._send_json(404, {"error": "DRAFT_NOT_FOUND"})
                            return
                        job_id_str = str(stored_draft["job_id"])
                        if job_id_str in state.submitted_jobs:
                            self._send_json(409, {"error": "DUPLICATE_APPLICATION"})
                            return
                        state.submitted_jobs.add(job_id_str)
                        receipt_id = "SIM-" + secrets.token_hex(6).upper()
                        receipt = {
                            "receipt_id": receipt_id,
                            "draft_id": draft_id,
                            "job_id": job_id_str,
                            "mode": "SYNTHETIC_TEST_ONLY",
                            "real_application_sent": False,
                            "real_email_sent": False,
                            "pdf_filename": stored_draft["pdf_filename"],
                            "pdf_bytes": stored_draft["pdf_bytes"],
                            "pdf_sha256": stored_draft["pdf_sha256"],
                            "approved_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                        }
                        state.receipts[receipt_id] = receipt
                        state.audit_events.append({"event": "receipt_generated", "receipt_id": receipt_id})
                    self._send_json(200, receipt)
                    return

                self._send_json(404, {"error": "NOT_FOUND"})

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self.base_url

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    def __enter__(self) -> SyntheticPortalServer:
        self.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.stop()


class SyntheticPortalSubmitter:
    """Submits a synthetic DRY_RUN application using in-memory Buffer PDF upload & confirmation gate."""

    def __init__(
        self,
        base_url: str,
        *,
        approve_gate: bool = True,
        client: httpx.Client | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.approve_gate = approve_gate
        self._owns_client = client is None
        self._client = client or httpx.Client(timeout=15.0)

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def submit(self, request: PortalSubmissionRequest) -> PortalSubmissionResponse:
        if request.mode is not OperatorMode.DRY_RUN:
            raise RuntimeError("SyntheticPortalSubmitter only operates in DRY_RUN mode")

        jobs_resp = self._client.get(f"{self.base_url}/api/jobs", headers=request.auth_headers)
        if jobs_resp.status_code != 200:
            return PortalSubmissionResponse(
                outcome="AUTH_REQUIRED" if jobs_resp.status_code == 401 else "GATE_BLOCKED",
                http_status=jobs_resp.status_code,
                body_text=jobs_resp.text,
                headers=dict(jobs_resp.headers),
                submitted_attempt_started=False,
            )

        content_type, body = encode_multipart_form(
            fields={
                "job_id": str(request.job_id),
                "candidate_name": "Synthetic Example Candidate",
                "candidate_email": "synthetic-test@example.invalid",
            },
            files={"resume_pdf": request.cv_pdf},
        )
        draft_headers = dict(request.auth_headers) | {"Content-Type": content_type}
        draft_resp = self._client.post(f"{self.base_url}/api/draft", content=body, headers=draft_headers)
        if draft_resp.status_code != 201:
            return PortalSubmissionResponse(
                outcome="AUTH_REQUIRED" if draft_resp.status_code == 401 else "GATE_BLOCKED",
                http_status=draft_resp.status_code,
                body_text=draft_resp.text,
                headers=dict(draft_resp.headers),
                submitted_attempt_started=False,
            )

        draft = draft_resp.json()
        if not self.approve_gate:
            return PortalSubmissionResponse(
                outcome="WAITING_USER",
                http_status=200,
                body_text="AWAITING_CONFIRMATION",
                submitted_attempt_started=False,
                pdf_sha256_echo=str(draft.get("pdf_sha256", "")),
            )

        confirm_resp = self._client.post(
            f"{self.base_url}/api/confirm/{draft['draft_id']}",
            json={"gate_approved": True, "confirm_phrase": CONFIRMATION_PHRASE},
            headers=request.auth_headers,
        )
        if confirm_resp.status_code != 200:
            return PortalSubmissionResponse(
                outcome="GATE_BLOCKED",
                http_status=confirm_resp.status_code,
                body_text=confirm_resp.text,
                headers=dict(confirm_resp.headers),
                submitted_attempt_started=True,
            )

        receipt_data = confirm_resp.json()
        return PortalSubmissionResponse(
            outcome="APPLIED_CONFIRMED",
            receipt={"id": str(receipt_data["receipt_id"]), "kind": "SIMULATED"},
            http_status=200,
            body_text="OK",
            submitted_attempt_started=True,
            pdf_sha256_echo=str(receipt_data.get("pdf_sha256", "")),
        )
