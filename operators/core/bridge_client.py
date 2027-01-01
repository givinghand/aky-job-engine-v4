"""Authoritative V3 Bridge API client matching docs/bridge.openapi.yaml (schema 3.0).

Rules enforced (docs/BRIDGE.md & docs/LOCAL_AGENT.md):
- Uses only ``Authorization: Bearer`` with a short-lived access token (never Supabase anon/service_role keys).
  With a service identity the token is fetched and renewed by itself, see ``session.py``.
- Every POST includes a stable ``Idempotency-Key`` (8..200 chars, UUID hex by default).
- Only HTTP 429 and 503 are retried, honoring ``Retry-After`` and reusing the exact same
  ``Idempotency-Key`` and payload. All other 4xx responses stop immediately.
- Strict DRY_RUN vs LIVE isolation: DRY_RUN accepts only ``SIM-`` / ``SIMULATED`` receipts;
  LIVE rejects ``SIM-`` / ``SIMULATED`` receipts.
- Never includes tokens or personal data in exceptions or log messages.
"""

from __future__ import annotations

import hashlib
import re
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import httpx

from .config import OperatorConfig, OperatorMode
from .session import Grant, ServiceSession


class BridgeError(RuntimeError):
    """Base error for Bridge API failures (never includes secrets)."""

    def __init__(self, status_code: int, code: str, message: str = "", retry_after: int | None = None) -> None:
        self.status_code = status_code
        self.code = code
        self.retry_after = retry_after
        super().__init__(message or f"Bridge error {status_code}: {code}")


class BridgeAuthError(BridgeError):
    """401 TOKEN_INVALID_OR_EXPIRED or Verify-JWT misconfiguration."""


class BridgeScopeError(BridgeError):
    """403 SCOPE_MISSING."""


class BridgeModeMismatchError(BridgeError):
    """403 MODE_MISMATCH or client-side mode mismatch."""


class BridgeStoppedError(BridgeError):
    """403 STOPPED."""


class BridgeConflictError(BridgeError):
    """409 conflict (LEASE_LOST, LEASE_HELD, REVISION_CHANGED, PACK_STALE, etc.)."""


class BridgeValidationError(BridgeError):
    """422 invalid data or client-side contract violation."""


class BridgeRateLimitError(BridgeError):
    """429 RATE_LIMIT after retries exhausted."""


class BridgeDegradedError(BridgeError):
    """503 DEGRADED or unreachable after retries exhausted."""


@dataclass(frozen=True)
class LeaseHandle:
    job_id: int
    application_id: int | None
    lease_id: str
    expires_at: str
    fencing_token: int
    revision: int
    work: str


@dataclass(frozen=True)
class PackFile:
    kind: str
    name: str
    sha256: str
    url: str


@dataclass(frozen=True)
class ApplicationPack:
    job_id: int
    application_id: int
    revision: int
    apply_url: str
    cv_version: int
    master: str
    content_hash: str
    files: tuple[PackFile, ...]
    expires_at: str


def _parse_json_safe(response: httpx.Response) -> dict[str, Any]:
    try:
        data = response.json()
        return data if isinstance(data, dict) else {"error": "NON_OBJECT_JSON"}
    except ValueError:
        return {"error": f"HTTP_{response.status_code}"}


def _validate_receipt_for_mode(mode: OperatorMode, outcome: str, receipt: dict[str, Any] | None) -> None:
    if outcome != "APPLIED_CONFIRMED":
        return
    if not receipt:
        raise BridgeValidationError(422, "RECEIPT_MISSING", "APPLIED_CONFIRMED requires a receipt")
    rid = str(receipt.get("id", "")).strip()
    kind = str(receipt.get("kind", "")).strip()
    if not (3 <= len(rid) <= 300):
        raise BridgeValidationError(422, "RECEIPT_MISSING", "Receipt id must be 3..300 characters")
    if mode is OperatorMode.DRY_RUN:
        if kind != "SIMULATED" or not rid.upper().startswith("SIM-"):
            raise BridgeValidationError(
                422,
                "DRY_RUN_TAKES_ONLY_SIM_RECEIPTS",
                "DRY_RUN mode accepts only SIMULATED receipts starting with SIM-",
            )
    else:
        if kind not in {"PORTAL_ID", "PORTAL_EMAIL", "USER_CONFIRMED"} or rid.upper().startswith("SIM-"):
            raise BridgeValidationError(
                422,
                "BAD_RECEIPT",
                "LIVE mode rejects SIMULATED or SIM- receipts",
            )
        if kind == "USER_CONFIRMED" and receipt.get("user_confirmed") is not True:
            raise BridgeValidationError(
                422,
                "USER_DID_NOT_CONFIRM",
                "USER_CONFIRMED receipts require user_confirmed=True",
            )


class OperatorBridgeClient:
    """Thin, contract-strict HTTP client for the AKY V3 Bridge."""

    def __init__(
        self,
        config: OperatorConfig,
        *,
        client: httpx.Client | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        config.validate()
        self.config = config
        self._owns_client = client is None
        self._client = client or httpx.Client(timeout=config.timeout_seconds)
        self._sleep = sleep_fn
        self._session = (
            ServiceSession(self._fetch_token, session_file=config.session_file) if config.service_secret else None
        )

    def _fetch_token(self, session_id: str | None) -> Grant:
        """POST /v3/token: the only request that carries the service secret."""
        body: dict[str, Any] = {
            "mode": self.config.mode.value,
            "schema_version": self.config.schema_version,
            "operator_id": self.config.operator_id,
        }
        if session_id:
            body["session_id"] = session_id
        try:
            data = self._request("POST", "/v3/token", json_body=body, bearer=self.config.service_secret)
        except BridgeConflictError as exc:
            if session_id and exc.code == "SESSION_ENDED":
                return self._fetch_token(None)
            raise
        if data.get("mode") != self.config.mode.value or data.get("operator_id") != self.config.operator_id:
            raise BridgeModeMismatchError(403, "MODE_MISMATCH", "The token belongs to another mode or operator")
        return Grant(str(data["access_token"]), float(data["expires_in"]), str(data["session_id"]))

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> OperatorBridgeClient:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def _headers(self, bearer: str, idempotency_key: str | None = None) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {bearer}",
            "Accept": "application/json",
        }
        if idempotency_key is not None:
            headers["Idempotency-Key"] = idempotency_key
            headers["Content-Type"] = "application/json"
        return headers

    def _raise_for_status(self, response: httpx.Response, body: dict[str, Any]) -> None:
        status = response.status_code
        code = str(body.get("error") or f"HTTP_{status}")
        retry_after_raw = response.headers.get("retry-after") or body.get("retry_after")
        retry_after_str = str(retry_after_raw) if retry_after_raw is not None else ""
        retry_after = int(retry_after_str) if retry_after_str.isdigit() else None
        schema_hdr = response.headers.get("x-schema-version")

        if status == 401:
            if schema_hdr != "3.0" and code != "TOKEN_INVALID_OR_EXPIRED":
                raise BridgeAuthError(401, "VERIFY_JWT_IS_ON", "Bridge returned 401 without schema 3.0 header")
            raise BridgeAuthError(401, code)
        if status == 403:
            if code == "SCOPE_MISSING":
                raise BridgeScopeError(403, code)
            if code == "MODE_MISMATCH":
                raise BridgeModeMismatchError(403, code)
            if code == "STOPPED":
                raise BridgeStoppedError(403, code)
            raise BridgeError(403, code)
        if status == 404:
            if schema_hdr != "3.0" and code != "UNKNOWN_JOB" and code != "UNKNOWN_PATH":
                raise BridgeError(404, "BRIDGE_NOT_DEPLOYED")
            raise BridgeError(404, code)
        if status == 409:
            raise BridgeConflictError(409, code)
        if status == 422:
            raise BridgeValidationError(422, code)
        if status == 429:
            raise BridgeRateLimitError(429, code, retry_after=retry_after)
        if status == 503:
            raise BridgeDegradedError(503, code, retry_after=retry_after)
        raise BridgeError(status, code)

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
        bearer: str | None = None,
    ) -> dict[str, Any]:
        url = f"{self.config.bridge_url}{path}"
        key = idempotency_key
        if method == "POST" and key is None:
            key = uuid.uuid4().hex
        if method == "POST" and (key is None or not (8 <= len(key) <= 200)):
            raise BridgeValidationError(422, "IDEMPOTENCY_KEY_MISSING", "Idempotency-Key must be 8..200 chars")

        attempts = max(1, self.config.max_retries + 1)
        last_error: BridgeError | None = None
        renewed = False
        attempt = -1

        while attempt + 1 < attempts:
            attempt += 1
            token = bearer or (self._session.token() if self._session else self.config.bridge_token)
            try:
                response = self._client.request(
                    method,
                    url,
                    params=params,
                    json=json_body if method == "POST" else None,
                    headers=self._headers(token, key if method == "POST" else None),
                )
            except httpx.HTTPError as exc:
                last_error = BridgeDegradedError(
                    503, "TRANSPORT_ERROR", f"Bridge transport error: {type(exc).__name__}"
                )
                if attempt + 1 < attempts:
                    self._sleep(min(float(2**attempt), self.config.max_retry_wait_seconds))
                    continue
                raise last_error from exc

            body = _parse_json_safe(response)
            if 200 <= response.status_code < 300:
                return body

            # The token died early (revoked, clock, sleep). Once: a new one, then the same request with the same key.
            # A 401 means that nothing was done, so this can never do a step twice.
            if response.status_code == 401 and self._session and bearer is None and not renewed:
                renewed = True
                self._session.renew(token)
                attempt -= 1
                continue

            if response.status_code in {429, 503} and attempt + 1 < attempts:
                retry_hdr = response.headers.get("retry-after") or body.get("retry_after")
                retry_str = str(retry_hdr) if retry_hdr is not None else ""
                wait_sec = float(int(retry_str)) if retry_str.isdigit() else float(2**attempt)
                self._sleep(min(wait_sec, self.config.max_retry_wait_seconds))
                continue

            self._raise_for_status(response, body)

        if last_error is not None:
            raise last_error
        raise BridgeDegradedError(503, "DEGRADED")

    # --- Read endpoints (x-scope: read) ---

    def doctor(self, *, enforce_mode_match: bool = True) -> dict[str, Any]:
        """GET /v3/doctor — validates schema 3.0 and optionally enforces mode match."""
        data = self._request("GET", "/v3/doctor")
        if data.get("schema_version") != "3.0":
            raise BridgeValidationError(422, "SCHEMA_VERSION", "Unexpected bridge schema_version")
        server_mode = str(data.get("mode", ""))
        if enforce_mode_match and server_mode != self.config.mode.value:
            raise BridgeModeMismatchError(
                403,
                "MODE_MISMATCH",
                f"Operator configured for {self.config.mode.value} but bridge is in {server_mode}",
            )
        return data

    def queue(
        self,
        *,
        limit: int | None = None,
        cursor: str | None = None,
        status: str | None = None,
    ) -> dict[str, Any]:
        """GET /v3/queue — returns queue items ordered by score desc."""
        effective_limit = self.config.queue_limit if limit is None else limit
        if not (1 <= effective_limit <= 10):
            raise BridgeValidationError(422, "LIMIT_1_TO_10", "limit must be between 1 and 10")
        params: dict[str, Any] = {"mode": self.config.mode.value, "limit": effective_limit}
        if cursor:
            params["cursor"] = cursor
        if status:
            params["status"] = status
        return self._request("GET", "/v3/queue", params=params)

    def status(self) -> dict[str, Any]:
        """GET /v3/status — counts only."""
        return self._request("GET", "/v3/status", params={"mode": self.config.mode.value})

    # --- Intake endpoint (x-scope: intake) ---

    def intake(
        self,
        *,
        source: str,
        url: str,
        title: str,
        employer: str,
        observed_at: str,
        location: str = "",
        full_text: str = "",
        requisition_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """POST /v3/intake — submit a user-observed posting to the central intake inbox."""
        body: dict[str, Any] = {
            "mode": self.config.mode.value,
            "schema_version": self.config.schema_version,
            "source": source,
            "url": url,
            "title": title,
            "employer": employer,
            "observed_at": observed_at,
        }
        if location:
            body["location"] = location
        if full_text:
            body["full_text"] = full_text
        if requisition_id:
            body["requisition_id"] = requisition_id
        return self._request("POST", "/v3/intake", json_body=body, idempotency_key=idempotency_key)

    # --- Motor B: many postings in, documents out ---

    def intake_batch(self, items: list[dict[str, Any]], idempotency_key: str | None = None) -> dict[str, Any]:
        """POST /v3/intake/batch — up to 20 full postings; one bad record does not stop the rest."""
        body = {"mode": self.config.mode.value, "schema_version": self.config.schema_version, "items": items}
        return self._request("POST", "/v3/intake/batch", json_body=body, idempotency_key=idempotency_key)

    def request_documents(self, job_ids: list[int]) -> dict[str, Any]:
        """POST /v3/documents/request — asks the V18 engine for the packages of up to 50 jobs."""
        return self._write("/v3/documents/request", job_ids=job_ids)

    def flow(self) -> list[dict[str, Any]]:
        """GET /v3/flow — where each posting this operator handed in stands."""
        return list(self._request("GET", "/v3/flow", params={"mode": self.config.mode.value})["items"])

    def documents(self, job_id: int) -> tuple[dict[str, Any], tuple[PackFile, ...]]:
        """GET /v3/documents/{id} — signed five-minute links and hashes; no lease, nothing is applied for."""
        data = self._request("GET", f"/v3/documents/{job_id}", params={"mode": self.config.mode.value})
        files = tuple(
            PackFile(kind=str(f["kind"]), name=str(f["name"]), sha256=str(f["sha256"]), url=str(f["url"]))
            for f in data.get("files", [])
        )
        return data, files

    # --- Platforms and channels (docs/CHANNELS.md) ---

    def platforms(self) -> list[dict[str, Any]]:
        """GET /v3/platforms — health of every platform."""
        return list(self._request("GET", "/v3/platforms", params={"mode": self.config.mode.value})["platforms"])

    def report_platform(self, platform: str, status: str) -> dict[str, Any]:
        """POST /v3/platforms/status — a wall or a recovery, seen by this operator."""
        return self._write("/v3/platforms/status", platform=platform, status=status)

    def job_channels(self, job_id: int) -> dict[str, Any]:
        """GET /v3/jobs/{id}/channels — the channels that the posting records of this opportunity name."""
        return self._request("GET", f"/v3/jobs/{job_id}/channels", params={"mode": self.config.mode.value})

    def reserve_submission(
        self, job_id: int, target_url: str, company: str, title: str, channel_key: str
    ) -> dict[str, Any]:
        """POST /v3/submissions — one attempt on one channel; refused when the target was used already."""
        return self._write(
            "/v3/submissions",
            job_id=job_id,
            target_url=target_url,
            company=company,
            title=title,
            channel_key=channel_key,
        )

    def submission_documents(self, submission_id: int, fencing_token: int) -> dict[str, Any]:
        params = {"mode": self.config.mode.value, "fencing_token": fencing_token}
        return self._request("GET", f"/v3/submissions/{submission_id}/documents", params=params)

    def submission_problem(self, submission_id: int, fencing_token: int, problem: str) -> dict[str, Any]:
        path = f"/v3/submissions/{submission_id}/document-problem"
        return self._write(path, fencing_token=fencing_token, problem=problem)

    def submission_submitting(self, submission_id: int, fencing_token: int) -> dict[str, Any]:
        """The last question before the button. A refusal means: do not press."""
        return self._write(f"/v3/submissions/{submission_id}/submitting", fencing_token=fencing_token)

    def submission_result(
        self, submission_id: int, fencing_token: int, outcome: str, receipt: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        extra = {"receipt": receipt} if receipt else {}
        path = f"/v3/submissions/{submission_id}/result"
        return self._write(path, fencing_token=fencing_token, outcome=outcome, **extra)

    # --- Batches: work that outlives the machine ---

    def _write(self, path: str, **fields: Any) -> dict[str, Any]:
        base = {"mode": self.config.mode.value, "schema_version": self.config.schema_version}
        return self._request("POST", path, json_body=base | fields)

    def open_batch(self, max_jobs: int) -> dict[str, Any]:
        """POST /v3/batches — goes on with the open batch of this operator, or starts one."""
        return self._write("/v3/batches", operator_id=self.config.operator_id, max_jobs=max_jobs)

    def pause_batch(self, batch_id: str, reason: str) -> dict[str, Any]:
        """POST /v3/batches/{id}/pause — says why the machine stops. The batch stays open."""
        return self._write(f"/v3/batches/{batch_id}/pause", reason=reason)

    def submitting(self, job_id: int, lease_id: str, fencing_token: int) -> dict[str, Any]:
        """POST /v3/jobs/{id}/submitting — the last question before the submit button. A refusal means: do not press."""
        return self._write(f"/v3/jobs/{job_id}/submitting", lease_id=lease_id, fencing_token=fencing_token)

    def handoff(
        self,
        job_id: int,
        lease_id: str,
        fencing_token: int,
        code: str,
        questions: tuple[dict[str, str | None], ...] = (),
    ) -> dict[str, Any]:
        """POST /v3/jobs/{id}/handoff — nothing was sent and a person goes on."""
        extra = {"questions": list(questions)} if questions else {}
        return self._write(
            f"/v3/jobs/{job_id}/handoff", lease_id=lease_id, fencing_token=fencing_token, code=code, **extra
        )

    # --- Job lifecycle endpoints ---

    def fetch_answers(self, job_id: int, lease_id: str, fencing_token: int, keys: tuple[str, ...]) -> dict[str, str]:
        """POST /v3/jobs/{id}/answers — the approved values for this form only, while the lease is held. Never log them."""
        out = self._request(
            "POST",
            f"/v3/jobs/{job_id}/answers",
            json_body={
                "mode": self.config.mode.value,
                "lease_id": lease_id,
                "fencing_token": fencing_token,
                "keys": list(keys),
            },
        )
        return {str(k): str(v) for k, v in out.get("answers", {}).items()}

    def claim(
        self,
        job_id: int,
        expected_revision: int,
        *,
        batch_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> LeaseHandle:
        """POST /v3/jobs/{id}/claim — acquire an authoritative 15-minute DB lease."""
        body: dict[str, Any] = {
            "mode": self.config.mode.value,
            "schema_version": self.config.schema_version,
            "expected_revision": expected_revision,
            "operator_id": self.config.operator_id,
        }
        if batch_id is not None:
            body["batch_id"] = batch_id
        data = self._request("POST", f"/v3/jobs/{job_id}/claim", json_body=body, idempotency_key=idempotency_key)
        return LeaseHandle(
            job_id=int(data["job_id"]),
            application_id=int(data["application_id"]) if data.get("application_id") is not None else None,
            lease_id=str(data["lease_id"]),
            expires_at=str(data["expires_at"]),
            fencing_token=int(data["fencing_token"]),
            revision=int(data["revision"]),
            work=str(data["work"]),
        )

    def heartbeat(
        self,
        job_id: int,
        lease_id: str,
        fencing_token: int,
        *,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """POST /v3/jobs/{id}/heartbeat — extend lease up to two hours total."""
        body = {
            "mode": self.config.mode.value,
            "schema_version": self.config.schema_version,
            "lease_id": lease_id,
            "fencing_token": fencing_token,
        }
        return self._request("POST", f"/v3/jobs/{job_id}/heartbeat", json_body=body, idempotency_key=idempotency_key)

    def update_jd(
        self,
        job_id: int,
        lease_id: str,
        fencing_token: int,
        expected_revision: int,
        *,
        source_url: str,
        observed_at: str,
        full_text: str,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """POST /v3/jobs/{id}/jd — attach full job description text (>= 400 chars)."""
        if len(full_text.strip()) < 400:
            raise BridgeValidationError(422, "TEXT_TOO_SHORT", "full_text must be at least 400 characters")
        body = {
            "mode": self.config.mode.value,
            "schema_version": self.config.schema_version,
            "lease_id": lease_id,
            "fencing_token": fencing_token,
            "expected_revision": expected_revision,
            "source_url": source_url,
            "observed_at": observed_at,
            "full_text": full_text,
        }
        return self._request("POST", f"/v3/jobs/{job_id}/jd", json_body=body, idempotency_key=idempotency_key)

    def fetch_pack(
        self,
        job_id: int,
        lease_id: str,
        fencing_token: int,
        expected_revision: int,
    ) -> ApplicationPack:
        """GET /v3/jobs/{id}/pack — retrieve signed 5-minute V18 pack metadata."""
        params = {
            "mode": self.config.mode.value,
            "lease_id": lease_id,
            "fencing_token": fencing_token,
            "expected_revision": expected_revision,
        }
        data = self._request("GET", f"/v3/jobs/{job_id}/pack", params=params)
        files = tuple(
            PackFile(
                kind=str(item["kind"]),
                name=str(item["name"]),
                sha256=str(item["sha256"]),
                url=str(item["url"]),
            )
            for item in data.get("files", [])
        )
        return ApplicationPack(
            job_id=int(data["job_id"]),
            application_id=int(data["application_id"]),
            revision=int(data["revision"]),
            apply_url=str(data["apply_url"]),
            cv_version=int(data["cv_version"]),
            master=str(data["master"]),
            content_hash=str(data["content_hash"]),
            files=files,
            expires_at=str(data["expires_at"]),
        )

    def download_pack_file(self, pack_file: PackFile) -> bytes:
        """Download a signed pack file into memory and verify its SHA-256 checksum."""
        if not pack_file.url.startswith(("https://", "http://127.0.0.1:", "http://localhost:")):
            raise BridgeValidationError(422, "BAD_PACK_URL", "Unsupported signed file URL scheme")
        if pack_file.url.startswith("http://") and not self.config.allow_insecure_loopback:
            raise BridgeValidationError(422, "BAD_PACK_URL", "Signed pack URL must use https://")
        resp = self._client.get(pack_file.url)
        if resp.status_code != 200:
            raise BridgeError(resp.status_code, "PACK_DOWNLOAD_FAILED")
        raw = resp.content
        actual_hash = hashlib.sha256(raw).hexdigest()
        if actual_hash.lower() != pack_file.sha256.lower():
            raise BridgeValidationError(422, "SHA256_MISMATCH", f"Pack file hash mismatch for {pack_file.kind}")
        return raw

    def report_result(
        self,
        job_id: int,
        lease_id: str,
        fencing_token: int,
        expected_revision: int,
        *,
        outcome: str,
        observed_at: str,
        receipt: dict[str, Any] | None = None,
        source: str | None = None,
        application_id: int | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """POST /v3/jobs/{id}/result — record final job outcome and end lease."""
        if outcome not in {"SUBMITTED_UNVERIFIED", "APPLIED_CONFIRMED", "WAITING_USER", "CLOSED"}:
            raise BridgeValidationError(422, "BAD_OUTCOME", f"Unsupported outcome: {outcome}")
        _validate_receipt_for_mode(self.config.mode, outcome, receipt)
        body: dict[str, Any] = {
            "mode": self.config.mode.value,
            "schema_version": self.config.schema_version,
            "lease_id": lease_id,
            "fencing_token": fencing_token,
            "expected_revision": expected_revision,
            "outcome": outcome,
            "observed_at": observed_at,
            "receipt": receipt,
        }
        if source is not None:
            body["source"] = source
        if application_id is not None:
            body["application_id"] = application_id
        return self._request("POST", f"/v3/jobs/{job_id}/result", json_body=body, idempotency_key=idempotency_key)

    def release(
        self,
        job_id: int,
        lease_id: str,
        fencing_token: int,
        *,
        reason: str,
        code: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """POST /v3/jobs/{id}/release — return lease (UNCERTAIN routes to human reconciliation)."""
        if reason not in {"NOT_STARTED", "STOPPED_BEFORE_SUBMIT", "UNCERTAIN"}:
            raise BridgeValidationError(422, "BAD_REASON", f"Unsupported release reason: {reason}")
        body = {
            "mode": self.config.mode.value,
            "schema_version": self.config.schema_version,
            "lease_id": lease_id,
            "fencing_token": fencing_token,
            "reason": reason,
        }
        if code:  # a code only, so that repeated failures can be told apart
            body["code"] = re.sub(r"[^A-Za-z0-9_/]", "_", code)[:80]
        return self._request("POST", f"/v3/jobs/{job_id}/release", json_body=body, idempotency_key=idempotency_key)
