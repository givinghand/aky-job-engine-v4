"""The same synthetic form without a browser: for machines that have none, such as the Windows test runner."""

from __future__ import annotations

import html
import re

import httpx

from .answers import Question, plan
from .browser_portal import CONTACT, LOOPBACK
from .config import OperatorMode
from .pdf_upload import encode_multipart_form
from .workflow import PortalSubmissionRequest, PortalSubmissionResponse


class FormPortalSubmitter:
    def __init__(self, base_url: str, client: httpx.Client | None = None) -> None:
        if httpx.URL(base_url).host not in LOOPBACK:
            raise ValueError("The DRY_RUN driver opens only the synthetic portal on this machine")
        self.base_url = base_url.rstrip("/")
        self._client = client or httpx.Client(timeout=15.0)

    def __enter__(self) -> FormPortalSubmitter:
        return self

    def __exit__(self, *_exc: object) -> None:
        self._client.close()

    def submit(self, request: PortalSubmissionRequest) -> PortalSubmissionResponse:
        if request.mode is not OperatorMode.DRY_RUN:
            raise RuntimeError("The form driver works in DRY_RUN only")
        url = f"{self.base_url}/apply/{request.job_id}"
        page = self._client.get(url)
        if "DUPLICATE_APPLICATION" in page.text:
            return PortalSubmissionResponse("ALREADY_APPLIED", http_status=page.status_code)
        if page.status_code != 200 or "<form" not in page.text:
            blocked = "AUTH_REQUIRED" if page.status_code == 401 else "GATE_BLOCKED"
            return PortalSubmissionResponse(blocked, http_status=page.status_code, body_text=page.text)
        found = re.findall(r"<label>([^<]*)<input name='(q\d+)' data-question (required)?", page.text)
        labels = [(name, Question(html.unescape(text), bool(need))) for text, name, need in found]
        todo = plan(tuple(q for _, q in labels), request.answers)
        if not todo.complete:
            return PortalSubmissionResponse("WAITING_USER", questions=todo.ask)
        fields = CONTACT | {name: f"SIM-ANSWER:{todo.fill[q.label]}" for name, q in labels if q.label in todo.fill}
        kind, body = encode_multipart_form(fields, {"resume_pdf": request.cv_pdf})
        request.before_submit()
        answer = self._client.post(url, content=body, headers={"Content-Type": kind})
        receipt = re.search(r"data-receipt='([^']+)' data-sha256='([0-9a-f]{64})'", answer.text)
        if not receipt:
            return PortalSubmissionResponse("SUBMITTED_UNVERIFIED", submitted_attempt_started=True)
        return PortalSubmissionResponse(
            "APPLIED_CONFIRMED",
            receipt={"id": receipt[1], "kind": "SIMULATED"},
            submitted_attempt_started=True,
            pdf_sha256_echo=receipt[2],
        )
