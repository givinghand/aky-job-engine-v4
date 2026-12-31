"""Works through a batch of applications, one after another, and can be stopped at any point.

The list and every result live in the database, not on this machine. When the machine ends (quota, time limit, crash)
the next start of the same command goes on with what is left:
- A job whose submit button was not pressed yet is free again at once.
- A job whose submit button was pressed and whose answer is unknown is never tried again. A person looks at the portal.
One failing job or portal never stops the others.
"""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

from .auth import AuthRegistry, SecurityGateKind
from .bridge_client import ApplicationPack, BridgeError, LeaseHandle, PackFile
from .config import OperatorMode
from .pdf_upload import PdfValidationError, verify_v18_pack_pdfs
from .workflow import PortalSubmissionRequest, PortalSubmissionResponse, PortalSubmitter, infer_platform

# After one of these the rest of the batch cannot work either.
STOPS = {"STOPPED", "MOTOR_OFF", "MODE_MISMATCH", "BATCH_NOT_YOURS", "TOKEN_INVALID_OR_EXPIRED", "SERVICE_CREDENTIAL_INVALID",
         "SCOPE_MISSING", "VERIFY_JWT_IS_ON"}  # fmt: skip
GATES = {
    SecurityGateKind.CAPTCHA: "CAPTCHA",
    SecurityGateKind.MFA: "MFA",
    SecurityGateKind.ACCESS_DENIED: "ACCESS_DENIED",
    SecurityGateKind.UNSUPPORTED_AUTH: "UNSUPPORTED_AUTH",
}


class BatchBridge(Protocol):
    def doctor(self) -> dict[str, Any]: ...
    def open_batch(self, max_jobs: int) -> dict[str, Any]: ...
    def pause_batch(self, batch_id: str, reason: str) -> dict[str, Any]: ...
    def claim(self, job_id: int, expected_revision: int, *, batch_id: str | None = None) -> LeaseHandle: ...
    def fetch_pack(self, job_id: int, lease_id: str, fencing_token: int, expected_revision: int) -> ApplicationPack: ...
    def download_pack_file(self, pack_file: PackFile) -> bytes: ...
    def submitting(self, job_id: int, lease_id: str, fencing_token: int) -> dict[str, Any]: ...
    def handoff(
        self,
        job_id: int,
        lease_id: str,
        fencing_token: int,
        code: str,
        questions: tuple[dict[str, str | None], ...] = (),
    ) -> dict[str, Any]: ...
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
    ) -> dict[str, Any]: ...
    def release(self, job_id: int, lease_id: str, fencing_token: int, *, reason: str) -> dict[str, Any]: ...


class _Stop(Exception):
    def __init__(self, code: str) -> None:
        self.code = code


@dataclass
class BatchReport:
    """Counts and codes only: this ends up in public logs."""

    state: str = "ERROR"  # DONE | PAUSED | BLOCKED | ERROR
    code: str = ""
    resumed: bool = False
    simulated: Counter[str] = field(default_factory=Counter)
    real_applications: int = 0  # this module cannot raise it: there is no LIVE driver
    jobs: list[dict[str, Any]] = field(default_factory=list)
    by_hand: dict[str, int] = field(default_factory=dict)
    counters: dict[str, Any] = field(default_factory=dict)
    left: int = 0
    seconds: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return {**self.__dict__, "simulated": dict(self.simulated), "seconds": round(self.seconds, 2)}


class BatchOperator:
    def __init__(
        self,
        bridge: BatchBridge,
        submitter: PortalSubmitter,
        *,
        mode: OperatorMode = OperatorMode.DRY_RUN,
        auth: AuthRegistry | None = None,
        should_stop: Callable[[], str | None] = lambda: None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if mode is not OperatorMode.DRY_RUN:
            raise ValueError("Batches work in DRY_RUN only")
        self.bridge, self.submitter, self.mode = bridge, submitter, mode
        self.auth = auth or AuthRegistry()
        self.should_stop, self.clock = should_stop, clock

    def run(self, max_jobs: int = 10, max_minutes: float = 25.0) -> BatchReport:
        """Batch after batch until nothing is left, the time is up or somebody says stop."""
        report, started = BatchReport(), self.clock()

        def over() -> str | None:
            return self.should_stop() or ("TIME_LIMIT" if self.clock() - started >= max_minutes * 60 else None)

        batch: dict[str, Any] = {}
        try:
            doctor = self.bridge.doctor()
            if doctor.get("stopped"):
                raise _Stop("STOPPED")
            seen: set[str] = set()
            while True:
                batch = self.bridge.open_batch(max_jobs)
                report.resumed = report.resumed or batch["resumed"] > 0
                report.by_hand, report.counters = batch["by_hand"], batch["counters"]
                todo = [i for i in batch["items"] if i["outcome"] is None]
                if not todo:
                    report.state = "DONE"
                    report.code = "NO_JOB_ON_A_PERMITTED_PORTAL" if batch["by_hand"] and not report.jobs else ""
                    break
                if batch["batch_id"] in seen and all(i["busy"] for i in todo):
                    report.state, report.code = "PAUSED", "WAITING_FOR_A_LEASE"
                    break
                seen.add(batch["batch_id"])
                for item in todo:
                    if reason := over():
                        self.bridge.pause_batch(batch["batch_id"], reason)
                        raise _Stop(reason)
                    if not item["busy"]:
                        self._one(item, batch, report)
        except _Stop as stop:
            report.state = "PAUSED" if stop.code in {"TIME_LIMIT", "QUOTA", "INTERRUPTED"} else "BLOCKED"
            report.code = stop.code
        except BridgeError as exc:
            report.state, report.code = "BLOCKED" if exc.code in STOPS else "ERROR", exc.code
        if report.state != "DONE":
            done = {j["job_id"] for j in report.jobs if j["final"]}
            report.left = sum(i["outcome"] is None and i["job_id"] not in done for i in batch.get("items", []))
        report.seconds = self.clock() - started
        return report

    def _one(self, item: dict[str, Any], batch: dict[str, Any], report: BatchReport) -> None:
        job = int(item["job_id"])
        try:
            lease = self.bridge.claim(job, int(item["revision"]), batch_id=batch["batch_id"])
        except BridgeError as exc:
            if exc.code in STOPS or exc.status_code == 503:
                raise
            self._note(report, job, "NOT_TAKEN", exc.code, final=False)
            return
        pressed = False

        def before_submit() -> None:
            nonlocal pressed
            self.bridge.submitting(job, lease.lease_id, lease.fencing_token)
            pressed = True

        try:
            outcome, code = self._apply(item, batch, lease, before_submit)
            self._note(report, job, outcome, code)
        except Exception as exc:  # of this job only; the message can hold page text, so only its code goes on
            code = exc.code if isinstance(exc, BridgeError) else type(exc).__name__
            outcome = "UNCERTAIN" if pressed else "RETRY_LATER"
            try:
                self.bridge.release(job, lease.lease_id, lease.fencing_token,
                                    reason="UNCERTAIN" if pressed else "STOPPED_BEFORE_SUBMIT")  # fmt: skip
            except BridgeError as second:  # the lease ends by itself, and the bridge draws the same conclusion
                code = f"{code}/{second.code}"
            self._note(report, job, outcome, code, final=pressed)
            if isinstance(exc, BridgeError) and (exc.code in STOPS or exc.status_code == 503):
                raise

    def _apply(
        self, item: dict[str, Any], batch: dict[str, Any], lease: LeaseHandle, before_submit: Callable[[], None]
    ) -> tuple[str, str]:
        job, held = lease.job_id, (lease.job_id, lease.lease_id, lease.fencing_token)
        if lease.work != "READY_TO_APPLY":
            self.bridge.release(*held, reason="NOT_STARTED")
            return "RETRY_LATER", f"WORK_{lease.work}"
        platform = infer_platform(str(item["url"]))
        self.auth.permit_public_form(platform)  # the bridge puts only jobs on permitted portals into a batch
        access = self.auth.resolve(platform, target_url=str(item["url"]))
        if not access.can_proceed:  # this portal showed a wall a moment ago: its other jobs do not knock again
            code = GATES.get(access.gate, "LOGIN_REQUIRED")
            self.bridge.handoff(*held, code)
            return "HANDOFF", code

        pack = self.bridge.fetch_pack(*held, lease.revision)
        pdfs = verify_v18_pack_pdfs(
            pack, {f.kind: self.bridge.download_pack_file(f) for f in pack.files if f.kind.endswith("_pdf")}
        )
        cv = pdfs["cv_pdf"]
        answer: PortalSubmissionResponse = self.submitter.submit(
            PortalSubmissionRequest(
                job_id=job, application_id=pack.application_id, platform=platform, apply_url=pack.apply_url, mode=self.mode,
                cv_pdf=cv, cover_letter_pdf=pdfs.get("cover_letter_pdf"), auth_headers=access.headers,
                before_submit=before_submit, answers=batch["answers"],
            )
        )  # fmt: skip
        if not answer.submitted_attempt_started:
            code = self._wall(platform, answer)
            self.bridge.handoff(*held, code, answer.questions if code == "UNKNOWN_QUESTION" else ())
            return "HANDOFF", code
        if answer.outcome == "APPLIED_CONFIRMED" and answer.pdf_sha256_echo != cv.sha256:
            raise PdfValidationError("UPLOADED_CV_DIFFERS")  # after the button: goes to a person as UNCERTAIN
        confirmed = answer.outcome == "APPLIED_CONFIRMED" and answer.receipt is not None
        outcome = "APPLIED_CONFIRMED" if confirmed else "SUBMITTED_UNVERIFIED"
        self.bridge.report_result(
            *held, lease.revision, outcome=outcome, observed_at=datetime.now(UTC).isoformat(),
            receipt=answer.receipt if confirmed else None, source=platform, application_id=pack.application_id,
        )  # fmt: skip
        return outcome, ""

    def _wall(self, platform: str, answer: PortalSubmissionResponse) -> str:
        if answer.questions:
            return "UNKNOWN_QUESTION"
        if answer.outcome == "ALREADY_APPLIED":
            return "ALREADY_APPLIED"
        gate = self.auth.record_runtime_gate(
            platform, status_code=answer.http_status, body_text=answer.body_text, headers=answer.headers
        )
        if gate.can_proceed:
            return "FORM_NOT_UNDERSTOOD"
        return GATES.get(gate.gate, "LOGIN_REQUIRED")

    @staticmethod
    def _note(report: BatchReport, job: int, outcome: str, code: str, *, final: bool = True) -> None:
        final = final and outcome != "RETRY_LATER"
        report.jobs.append({"job_id": job, "outcome": outcome, "code": code, "final": final})
        report.simulated[outcome.lower()] += 1
