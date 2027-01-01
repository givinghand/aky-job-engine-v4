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
from functools import partial
from typing import Any, Protocol

import httpx

from .auth import AuthRegistry, AuthStatus, SecurityGateKind
from .bridge_client import ApplicationPack, BridgeConflictError, BridgeError, LeaseHandle, PackFile
from .config import OperatorMode
from .pdf_upload import InMemoryPdfPayload, PdfValidationError, is_pack_expired, verify_v18_pack_pdfs
from .platform_state import DETAIL_CODES, PERSON_NEEDED, WALL_STATUS, handoff_code, platform_key, tell
from .workflow import (
    DuplicateApplicationGuard,
    PortalSubmissionRequest,
    PortalSubmissionResponse,
    PortalSubmitter,
    infer_platform,
)

# After one of these the rest of the batch cannot work either.
STOPS = {"STOPPED", "MOTOR_OFF", "MODE_MISMATCH", "BATCH_NOT_YOURS", "TOKEN_INVALID_OR_EXPIRED", "SERVICE_CREDENTIAL_INVALID",
         "SCOPE_MISSING", "VERIFY_JWT_IS_ON"}  # fmt: skip
GATES = {
    SecurityGateKind.CAPTCHA: "CAPTCHA",
    SecurityGateKind.MFA: "MFA",
    SecurityGateKind.ACCESS_DENIED: "ACCESS_DENIED",
    SecurityGateKind.UNSUPPORTED_AUTH: "UNSUPPORTED_AUTH",
    SecurityGateKind.ACCOUNT_RESTRICTED: "ACCOUNT_RESTRICTED",
    SecurityGateKind.RATE_LIMITED: "RATE_LIMITED",
    SecurityGateKind.MAINTENANCE: "MAINTENANCE",
}
DEFERRED_PLATFORM_GATES = frozenset({"RATE_LIMITED", "MAINTENANCE"})
DEFERRED_PACK_CODES = frozenset({"NOT_READY", "PACK_STALE", "NEEDS_JD"})
SIGNED_URL_EXPIRED_STATUSES = frozenset({400, 401, 403, 404, 410})
USED_TARGET_CODES = frozenset({"TARGET_ALREADY_USED", "CHANNEL_ALREADY_USED"})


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
    def release(
        self, job_id: int, lease_id: str, fencing_token: int, *, reason: str, code: str | None = None
    ) -> dict[str, Any]: ...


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
    halted_platforms: list[str] = field(default_factory=list)
    waiting_platforms: list[dict[str, Any]] = field(default_factory=list)  # kept back by the bridge, across runs
    platform_notices: list[dict[str, str]] = field(default_factory=list)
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
        duplicate_guard: DuplicateApplicationGuard | None = None,
        should_stop: Callable[[], str | None] = lambda: None,
        clock: Callable[[], float] = time.monotonic,
        # OperatorBridgeClient.fetch_answers. Left out in DRY_RUN runs: placeholders are enough there.
        read_answers: Callable[[int, str, int, tuple[str, ...]], dict[str, str]] | None = None,
    ) -> None:
        if mode is not OperatorMode.DRY_RUN:
            raise ValueError("Batches work in DRY_RUN only")
        self.read_answers = read_answers
        self.bridge, self.submitter, self.mode = bridge, submitter, mode
        self.auth = auth or AuthRegistry()
        self.duplicate_guard = duplicate_guard or DuplicateApplicationGuard()
        self.should_stop, self.clock = should_stop, clock

    def run(self, max_jobs: int = 10, max_minutes: float = 25.0) -> BatchReport:
        """Batch after batch until nothing is left, the time is up or somebody says stop."""
        report, started = BatchReport(), self.clock()

        def over() -> str | None:
            return self.should_stop() or ("TIME_LIMIT" if self.clock() - started >= max_minutes * 60 else None)

        batch: dict[str, Any] = {}
        paused_platforms: set[str] = set()
        paused_jobs_noted: set[int] = set()
        deferred_cv_jobs: set[int] = set()
        skipped_jobs: set[int] = set()
        try:
            doctor = self.bridge.doctor()
            if doctor.get("stopped"):
                raise _Stop("STOPPED")
            seen: set[str] = set()
            while True:
                batch = self.bridge.open_batch(max_jobs)
                report.resumed = report.resumed or batch["resumed"] > 0
                report.by_hand, report.counters = batch["by_hand"], batch["counters"]
                report.waiting_platforms = list(batch.get("waiting_platforms", []))
                todo = [i for i in batch["items"] if i["outcome"] is None]
                if not todo:
                    report.state = "DONE"
                    report.code = "NO_JOB_ON_A_PERMITTED_PORTAL" if batch["by_hand"] and not report.jobs else ""
                    if report.waiting_platforms:
                        needs_person = any(w["status"] in PERSON_NEEDED for w in report.waiting_platforms)
                        report.state = "PAUSED"
                        report.code = "PLATFORM_AUTH_REQUIRED" if needs_person else "PLATFORM_WAITING"
                    break

                def _item_paused_platform(it: dict[str, Any]) -> bool:
                    return infer_platform(str(it.get("url", ""))) in paused_platforms

                runnable = [
                    i
                    for i in todo
                    if not i["busy"]
                    and not _item_paused_platform(i)
                    and int(i["job_id"]) not in deferred_cv_jobs
                    and int(i["job_id"]) not in skipped_jobs
                ]
                if batch["batch_id"] in seen and not runnable:
                    if any(_item_paused_platform(i) for i in todo):
                        report.state, report.code = "PAUSED", "PLATFORM_AUTH_REQUIRED"
                    elif any(int(i["job_id"]) in deferred_cv_jobs for i in todo):
                        report.state, report.code = "PAUSED", "CV_NOT_READY_DEFERRED"
                    elif any(i["busy"] for i in todo):
                        report.state, report.code = "PAUSED", "WAITING_FOR_A_LEASE"
                    else:
                        report.state, report.code = "DONE", ""
                    break

                seen.add(batch["batch_id"])
                for item in todo:
                    if reason := over():
                        self.bridge.pause_batch(batch["batch_id"], reason)
                        raise _Stop(reason)
                    if item["busy"]:
                        continue
                    job_id = int(item["job_id"])
                    if job_id in deferred_cv_jobs or job_id in skipped_jobs:
                        continue
                    platform = infer_platform(str(item.get("url", "")))
                    if platform in paused_platforms:
                        if job_id not in paused_jobs_noted:
                            paused_jobs_noted.add(job_id)
                            self._note(report, job_id, "PLATFORM_PAUSED", "LOGIN_REQUIRED", final=False)
                        continue
                    self._one(item, batch, report, paused_platforms, deferred_cv_jobs, skipped_jobs)
        except _Stop as stop:
            report.state = "PAUSED" if stop.code in {"TIME_LIMIT", "QUOTA", "INTERRUPTED"} else "BLOCKED"
            report.code = stop.code
        except BridgeError as exc:
            report.state, report.code = "BLOCKED" if exc.code in STOPS else "ERROR", exc.code
        if report.state != "DONE":
            done = {j["job_id"] for j in report.jobs if j["final"]}
            report.left = sum(i["outcome"] is None and i["job_id"] not in done for i in batch.get("items", []))
        report.halted_platforms = sorted(
            set(self.auth.halted_platforms) | {str(w["platform"]) for w in report.waiting_platforms}
        )
        report.platform_notices = [
            {"platform": n.platform, "status": n.status.value, "gate": n.gate.value, "reason": n.reason}
            for n in self.auth.owner_notices
        ]
        report.seconds = self.clock() - started
        return report

    def _one(
        self,
        item: dict[str, Any],
        batch: dict[str, Any],
        report: BatchReport,
        paused_platforms: set[str],
        deferred_cv_jobs: set[int],
        skipped_jobs: set[int],
    ) -> None:
        job = int(item["job_id"])
        apply_url = str(item.get("url", ""))
        channel = str(item.get("channel") or infer_platform(apply_url))
        if self.duplicate_guard.is_duplicate(job, None, self.mode, channel=channel, target_url=apply_url):
            skipped_jobs.add(job)
            self._note(report, job, "SKIPPED", "DUPLICATE_TARGET_PREVENTED", final=False)
            return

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
            outcome, code, detail_code = self._apply(
                item, batch, lease, before_submit, paused_platforms, deferred_cv_jobs
            )
            if outcome == "SKIPPED":
                skipped_jobs.add(job)
            self._note(report, job, outcome, code, detail_code=detail_code)
        except Exception as exc:  # of this job only; the message can hold page text, so only its code goes on
            code = exc.code if isinstance(exc, BridgeError) else type(exc).__name__
            outcome = "UNCERTAIN" if pressed else "RETRY_LATER"
            if not pressed and isinstance(exc, (ConnectionError, TimeoutError, httpx.TransportError)):
                tell(self.bridge, str(item.get("channel_key") or platform_key(apply_url)), "NETWORK_ERROR")
            try:
                self.bridge.release(
                    job,
                    lease.lease_id,
                    lease.fencing_token,
                    reason="UNCERTAIN" if pressed else "STOPPED_BEFORE_SUBMIT",
                    code=code,
                )
            except BridgeError as second:  # the lease ends by itself, and the bridge draws the same conclusion
                code = f"{code}/{second.code}"
            self._note(report, job, outcome, code, final=pressed)
            if isinstance(exc, BridgeError) and (exc.code in STOPS or exc.status_code == 503):
                raise

    def _fetch_verified_pack(
        self,
        job: int,
        lease: LeaseHandle,
    ) -> tuple[ApplicationPack, dict[str, InMemoryPdfPayload]]:
        """Fetch signed pack, refresh once if signed links expired, and verify job_id, revision, master, and SHA-256."""
        held = (lease.job_id, lease.lease_id, lease.fencing_token)
        pack = self.bridge.fetch_pack(*held, lease.revision)
        if is_pack_expired(pack.expires_at):
            pack = self.bridge.fetch_pack(*held, lease.revision)

        refreshed = False
        while True:
            try:
                buffers = {f.kind: self.bridge.download_pack_file(f) for f in pack.files if f.kind.endswith("_pdf")}
                break
            except BridgeError as exc:
                if (
                    not refreshed
                    and exc.code == "PACK_DOWNLOAD_FAILED"
                    and exc.status_code in SIGNED_URL_EXPIRED_STATUSES
                ):
                    refreshed = True
                    pack = self.bridge.fetch_pack(*held, lease.revision)
                    continue
                raise

        pdfs = verify_v18_pack_pdfs(
            pack,
            buffers,
            expected_job_id=job,
            expected_revision=lease.revision,
        )
        return pack, pdfs

    def _apply(
        self,
        item: dict[str, Any],
        batch: dict[str, Any],
        lease: LeaseHandle,
        before_submit: Callable[[], None],
        paused_platforms: set[str],
        deferred_cv_jobs: set[int],
    ) -> tuple[str, str, str]:
        job, held = lease.job_id, (lease.job_id, lease.lease_id, lease.fencing_token)
        if lease.work != "READY_TO_APPLY":
            self.bridge.release(*held, reason="NOT_STARTED", code=f"WORK_{lease.work}")
            deferred_cv_jobs.add(job)
            return "RETRY_LATER", f"WORK_{lease.work}", ""

        apply_url = str(item["url"])
        platform = infer_platform(apply_url)
        channel = str(item.get("channel_key") or item.get("channel") or platform)
        health_key = str(item.get("channel_key") or platform_key(apply_url))
        self.auth.permit_public_form(platform)  # the bridge puts only jobs on permitted portals into a batch
        access = self.auth.resolve(platform, target_url=apply_url)
        if not access.can_proceed:  # this portal showed a wall a moment ago: its other jobs do not knock again
            code = GATES.get(access.gate, "LOGIN_REQUIRED")
            if access.status is AuthStatus.AUTH_REQUIRED:
                paused_platforms.add(platform)
            self.bridge.handoff(*held, code)
            return "HANDOFF", code, ""

        try:
            pack, pdfs = self._fetch_verified_pack(job, lease)
        except BridgeConflictError as exc:
            if exc.code in DEFERRED_PACK_CODES:
                self.bridge.release(*held, reason="NOT_STARTED", code=f"WORK_{exc.code}")
                deferred_cv_jobs.add(job)
                return "RETRY_LATER", "CV_NOT_READY_DEFERRED", exc.code
            if exc.code.startswith("PLATFORM_"):  # another run or operator met a wall there: nothing is tried
                self.bridge.release(*held, reason="NOT_STARTED")
                paused_platforms.add(platform)
                return "PLATFORM_PAUSED", exc.code, ""
            if exc.code in USED_TARGET_CODES:
                self.bridge.release(*held, reason="NOT_STARTED")
                return "SKIPPED", "DUPLICATE_TARGET_PREVENTED", exc.code
            raise

        if self.duplicate_guard.is_duplicate(
            job, pack.application_id, self.mode, channel=channel, target_url=pack.apply_url
        ):
            self.bridge.handoff(*held, "ALREADY_APPLIED")
            return "HANDOFF", "ALREADY_APPLIED", "DUPLICATE_TARGET_PREVENTED"

        cv = pdfs["cv_pdf"]
        answer: PortalSubmissionResponse = self.submitter.submit(
            PortalSubmissionRequest(
                job_id=job,
                application_id=pack.application_id,
                platform=platform,
                apply_url=pack.apply_url,
                mode=self.mode,
                cv_pdf=cv,
                cover_letter_pdf=pdfs.get("cover_letter_pdf"),
                auth_headers=access.headers,
                before_submit=before_submit,
                answers=batch["answers"],
                expected_title=str(item.get("title", "")),
                channel=channel,
                owner_answered=tuple(str(q) for q in item.get("owner_answers", ())),
                answer_values=partial(self.read_answers, *held) if self.read_answers else None,
            )
        )
        if not answer.submitted_attempt_started:
            if answer.outcome == "CLOSED":
                self.bridge.report_result(
                    *held,
                    lease.revision,
                    outcome="CLOSED",
                    observed_at=datetime.now(UTC).isoformat(),
                    source=platform,
                    application_id=pack.application_id,
                )
                return "CLOSED", "JOB_CLOSED", ""
            code, detail = self._wall(platform, answer)
            if code in DEFERRED_PLATFORM_GATES:
                paused_platforms.add(platform)
                tell(self.bridge, health_key, WALL_STATUS[code])
                self.bridge.release(*held, reason="STOPPED_BEFORE_SUBMIT", code=code)
                return "PLATFORM_PAUSED", code, detail
            handoff_arg = "ACCESS_DENIED" if code == "ACCOUNT_RESTRICTED" else code
            specific = handoff_code(handoff_arg, detail)
            questions = answer.questions if specific in {"UNKNOWN_QUESTION", "FORM_CHANGED"} else ()
            try:
                self.bridge.handoff(*held, specific, questions)
            except BridgeError as exc:  # a bridge without the detailed codes takes the general one
                if exc.code != "BAD_CODE" or specific == handoff_arg:
                    raise
                specific = handoff_arg
                self.bridge.handoff(*held, handoff_arg, answer.questions if handoff_arg == "UNKNOWN_QUESTION" else ())
            if code in WALL_STATUS:
                paused_platforms.add(platform)
                tell(self.bridge, health_key, WALL_STATUS[code])
            return "HANDOFF", specific, detail

        if answer.outcome == "APPLIED_CONFIRMED" and answer.pdf_sha256_echo != cv.sha256:
            raise PdfValidationError("UPLOADED_CV_DIFFERS")  # after the button: goes to a person as UNCERTAIN
        if (
            answer.outcome == "APPLIED_CONFIRMED"
            and answer.uploaded_filename is not None
            and answer.uploaded_filename != cv.name
        ):
            raise PdfValidationError("UPLOADED_FILENAME_DIFFERS")

        confirmed = answer.outcome == "APPLIED_CONFIRMED" and answer.receipt is not None
        outcome = "APPLIED_CONFIRMED" if confirmed else "SUBMITTED_UNVERIFIED"
        self.bridge.report_result(
            *held,
            lease.revision,
            outcome=outcome,
            observed_at=datetime.now(UTC).isoformat(),
            receipt=answer.receipt if confirmed else None,
            source=platform,
            application_id=pack.application_id,
        )
        self.duplicate_guard.mark_processed(
            job, pack.application_id, self.mode, channel=channel, target_url=pack.apply_url
        )
        self.duplicate_guard.mark_processed(job, None, self.mode, channel=channel, target_url=pack.apply_url)
        if health_key in batch.get("recovering", ()):
            tell(self.bridge, health_key, "HEALTHY")
        return outcome, "", ""

    def _wall(self, platform: str, answer: PortalSubmissionResponse) -> tuple[str, str]:
        if answer.questions:
            return "UNKNOWN_QUESTION", answer.portal_code or "UNKNOWN_QUESTION"
        if answer.outcome == "ALREADY_APPLIED":
            return "ALREADY_APPLIED", "ALREADY_APPLIED"
        if answer.portal_code and answer.portal_code not in {"", "UNKNOWN_QUESTION", "ALREADY_APPLIED"}:
            return "FORM_NOT_UNDERSTOOD", answer.portal_code
        gate = self.auth.record_runtime_gate(
            platform, status_code=answer.http_status, body_text=answer.body_text, headers=answer.headers
        )
        if gate.can_proceed:
            return "FORM_NOT_UNDERSTOOD", answer.portal_code
        return GATES.get(gate.gate, "LOGIN_REQUIRED"), gate.reason

    @staticmethod
    def _note(
        report: BatchReport,
        job: int,
        outcome: str,
        code: str,
        *,
        final: bool = True,
        detail_code: str = "",
    ) -> None:
        final = final and outcome not in {"RETRY_LATER", "PLATFORM_PAUSED", "SKIPPED"}
        entry: dict[str, Any] = {"job_id": job, "outcome": outcome, "code": code, "final": final}
        if detail_code and (detail_code != code or detail_code in DETAIL_CODES):
            entry["detail_code"] = detail_code
        report.jobs.append(entry)
        report.simulated[outcome.lower()] += 1
