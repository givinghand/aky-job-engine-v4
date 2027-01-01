"""Core operator workflow shared by Cloud and Local executors.

Design guarantees:
- Single V3 Bridge API contract and single authoritative PostgreSQL lease table.
- Strict DRY_RUN vs LIVE isolation.
- Duplicate-application prevention (in-run guard + server lease/idempotency/reconciliation).
- Per-platform authentication and security-gate fault isolation: a session expiry, CAPTCHA,
  or MFA halt on one platform stops ONLY that platform and lets unrelated jobs continue.
- Never logs secrets, tokens, job titles, employers, candidate details, or URLs.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol
from urllib.parse import urlparse

from .auth import AuthRegistry, AuthStatus, SecurityGateKind, is_restricted_url
from .bridge_client import (
    ApplicationPack,
    BridgeAuthError,
    BridgeConflictError,
    BridgeError,
    BridgeModeMismatchError,
    BridgeScopeError,
    BridgeStoppedError,
    LeaseHandle,
    OperatorBridgeClient,
)
from .config import OperatorConfig, OperatorMode, format_safe_event
from .pdf_upload import InMemoryPdfPayload, PdfValidationError, verify_v18_pack_pdfs
from .security import canonical_form_target


@dataclass(frozen=True)
class PortalSubmissionRequest:
    job_id: int
    application_id: int
    platform: str
    apply_url: str
    mode: OperatorMode
    cv_pdf: InMemoryPdfPayload
    cover_letter_pdf: InMemoryPdfPayload | None
    auth_headers: dict[str, str] = field(default_factory=dict, repr=False)
    # Called right before the submit button. When it raises, the button is not pressed.
    before_submit: Callable[[], object] = lambda: None
    answers: dict[str, str] = field(default_factory=dict)  # name of an approved answer -> APPROVED | ASK_OWNER
    expected_title: str = ""
    channel: str = ""
    owner_answered: tuple[str, ...] = ()  # questions of this job that the owner answered
    # Gives the approved values of the named answers for this job only. None: the form gets placeholders.
    answer_values: Callable[[tuple[str, ...]], dict[str, str]] | None = field(default=None, repr=False)


@dataclass(frozen=True)
class PortalSubmissionResponse:
    outcome: str  # APPLIED_CONFIRMED | SUBMITTED_UNVERIFIED | WAITING_USER | CLOSED | GATE_BLOCKED | AUTH_REQUIRED
    receipt: dict[str, Any] | None = None
    http_status: int = 200
    body_text: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    submitted_attempt_started: bool = False
    pdf_sha256_echo: str | None = None
    questions: tuple[dict[str, str | None], ...] = ()  # required questions without an approved answer
    uploaded_filename: str | None = None
    portal_code: str = ""  # fine-grained pre-submit stop reason (JOB_CLOSED, EXTERNAL_ATS_REDIRECT, etc.)


class PortalSubmitter(Protocol):
    def submit(self, request: PortalSubmissionRequest) -> PortalSubmissionResponse: ...


class DuplicateApplicationGuard:
    """In-memory duplicate submission guard complementing authoritative DB leases.

    Multi-channel rule: applying to the same posting via independent channels (e.g. LinkedIn vs
    Kariyer.net vs company site) is allowed and never blocked by another channel. Re-submitting to
    the same canonical target form or the same (job_id, application_id, channel) is always blocked.
    """

    def __init__(self) -> None:
        self._processed: set[tuple[int, int | None, str, str]] = set()
        self._target_urls: set[tuple[str, str, str]] = set()

    def is_duplicate(
        self,
        job_id: int,
        application_id: int | None,
        mode: OperatorMode,
        *,
        channel: str = "",
        target_url: str = "",
    ) -> bool:
        norm_channel = channel.strip().lower()
        if (job_id, application_id, norm_channel, mode.value) in self._processed:
            return True
        canon = canonical_form_target(target_url)
        return bool(canon and (norm_channel, canon, mode.value) in self._target_urls)

    def mark_processed(
        self,
        job_id: int,
        application_id: int | None,
        mode: OperatorMode,
        *,
        channel: str = "",
        target_url: str = "",
    ) -> None:
        norm_channel = channel.strip().lower()
        self._processed.add((job_id, application_id, norm_channel, mode.value))
        canon = canonical_form_target(target_url)
        if canon:
            self._target_urls.add((norm_channel, canon, mode.value))


@dataclass
class JobRunRecord:
    job_id: int
    platform: str
    action: str
    status: str
    code: str = ""
    receipt_kind: str = ""
    pdf_sha256: str = ""


@dataclass
class WorkflowSummary:
    runtime: str
    mode: str
    operator_id: str
    stopped: bool = False
    bridge_status: str = "OK"
    processed: int = 0
    confirmed: int = 0
    manual_handoffs: int = 0
    halted_platforms: list[str] = field(default_factory=list)
    records: list[JobRunRecord] = field(default_factory=list)
    events: list[str] = field(default_factory=list)


def infer_platform(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    if "linkedin.com" in host:
        return "linkedin"
    if "indeed.com" in host:
        return "indeed"
    if "kariyer.net" in host:
        return "kariyer.net"
    if "glassdoor.com" in host:
        return "glassdoor"
    if host in {"127.0.0.1", "localhost"}:
        return "synthetic_portal"
    return host or "unknown"


class OperatorWorkflow:
    """Deterministic, fault-isolated operator run loop over the shared V3 Bridge."""

    def __init__(
        self,
        config: OperatorConfig,
        bridge: OperatorBridgeClient,
        auth: AuthRegistry,
        submitter: PortalSubmitter | None = None,
        duplicate_guard: DuplicateApplicationGuard | None = None,
    ) -> None:
        self.config = config
        self.bridge = bridge
        self.auth = auth
        self.submitter = submitter
        self.duplicate_guard = duplicate_guard or DuplicateApplicationGuard()

    def _now_iso(self) -> str:
        return datetime.now(UTC).isoformat().replace("+00:00", "Z")

    def run_once(self, *, limit: int | None = None, status_filter: str | None = None) -> WorkflowSummary:
        summary = WorkflowSummary(
            runtime=self.config.runtime.value,
            mode=self.config.mode.value,
            operator_id=self.config.operator_id,
        )

        try:
            doc = self.bridge.doctor(enforce_mode_match=True)
        except (BridgeAuthError, BridgeModeMismatchError, BridgeScopeError, BridgeError) as exc:
            summary.bridge_status = exc.code
            summary.events.append(format_safe_event("bridge_doctor_failed", code=exc.code, status=exc.status_code))
            return summary

        if doc.get("stopped"):
            summary.stopped = True
            summary.bridge_status = "STOPPED"
            summary.events.append(format_safe_event("bridge_stopped", mode=self.config.mode.value))
            return summary

        scopes = set(doc.get("scopes") or [])
        queue_page = self.bridge.queue(limit=limit, status=status_filter)
        items: list[dict[str, Any]] = list(queue_page.get("items") or [])
        summary.events.append(
            format_safe_event(
                "queue_loaded", count=len(items), mode=self.config.mode.value, runtime=self.config.runtime.value
            )
        )

        for item in items:
            job_id = int(item["job_id"])
            revision = int(item["revision"])
            apply_url = str(item.get("url", ""))
            platform = infer_platform(apply_url)

            if is_restricted_url(apply_url):
                summary.manual_handoffs += 1
                summary.records.append(
                    JobRunRecord(job_id, platform, "handoff", "MANUAL_HANDOFF", "RESTRICTED_PLATFORM")
                )
                summary.events.append(format_safe_event("job_manual_handoff", job_id=job_id, platform=platform))
                continue

            auth_result = self.auth.resolve(platform, target_url=apply_url)
            if not auth_result.can_proceed:
                if auth_result.status is AuthStatus.MANUAL_HANDOFF:
                    summary.manual_handoffs += 1
                summary.records.append(
                    JobRunRecord(job_id, platform, "auth_check", auth_result.status.value, auth_result.reason)
                )
                summary.events.append(
                    format_safe_event(
                        "platform_skipped",
                        job_id=job_id,
                        platform=platform,
                        status=auth_result.status.value,
                        code=auth_result.reason,
                        gate=auth_result.gate.value,
                    )
                )
                continue

            if "claim" not in scopes:
                summary.records.append(JobRunRecord(job_id, platform, "claim", "SKIPPED", "SCOPE_MISSING"))
                summary.events.append(format_safe_event("job_scope_limited", job_id=job_id, required="claim"))
                continue

            if self.duplicate_guard.is_duplicate(job_id, None, self.config.mode):
                summary.records.append(JobRunRecord(job_id, platform, "dedupe", "SKIPPED", "DUPLICATE_PREVENTED"))
                continue

            self._process_single_job(
                job_id=job_id,
                revision=revision,
                platform=platform,
                auth_headers=auth_result.headers,
                scopes=scopes,
                summary=summary,
            )

        summary.halted_platforms = sorted(self.auth.halted_platforms.keys())
        return summary

    def _process_single_job(
        self,
        *,
        job_id: int,
        revision: int,
        platform: str,
        auth_headers: dict[str, str],
        scopes: set[str],
        summary: WorkflowSummary,
    ) -> None:
        try:
            lease: LeaseHandle = self.bridge.claim(job_id, revision)
        except (BridgeConflictError, BridgeStoppedError, BridgeScopeError, BridgeError) as exc:
            summary.records.append(JobRunRecord(job_id, platform, "claim", "STOPPED", exc.code))
            summary.events.append(format_safe_event("job_claim_refused", job_id=job_id, code=exc.code))
            return

        if self.duplicate_guard.is_duplicate(job_id, lease.application_id, self.config.mode):
            self.bridge.release(job_id, lease.lease_id, lease.fencing_token, reason="NOT_STARTED")
            summary.records.append(JobRunRecord(job_id, platform, "dedupe", "RELEASED", "DUPLICATE_PREVENTED"))
            return

        if lease.work != "READY_TO_APPLY" or self.submitter is None or "pack" not in scopes or "result" not in scopes:
            self.bridge.release(job_id, lease.lease_id, lease.fencing_token, reason="NOT_STARTED")
            summary.records.append(JobRunRecord(job_id, platform, "release", "RELEASED", f"WORK_{lease.work}"))
            return

        try:
            pack: ApplicationPack = self.bridge.fetch_pack(job_id, lease.lease_id, lease.fencing_token, lease.revision)
            buffers: dict[str, bytes] = {}
            for pack_file in pack.files:
                if pack_file.kind.endswith("_pdf"):
                    buffers[pack_file.kind] = self.bridge.download_pack_file(pack_file)
            verified_pdfs = verify_v18_pack_pdfs(pack, buffers)
        except (BridgeError, PdfValidationError) as exc:
            code = exc.code if isinstance(exc, BridgeError) else "PDF_VERIFY_FAILED"
            self.bridge.release(job_id, lease.lease_id, lease.fencing_token, reason="STOPPED_BEFORE_SUBMIT")
            summary.records.append(JobRunRecord(job_id, platform, "pack", "RELEASED", code))
            summary.events.append(format_safe_event("pack_failed", job_id=job_id, code=code))
            return

        cv_pdf = verified_pdfs["cv_pdf"]
        cover_pdf = verified_pdfs.get("cover_letter_pdf")
        submission = self.submitter.submit(
            PortalSubmissionRequest(
                job_id=job_id,
                application_id=pack.application_id,
                platform=platform,
                apply_url=pack.apply_url,
                mode=self.config.mode,
                cv_pdf=cv_pdf,
                cover_letter_pdf=cover_pdf,
                auth_headers=auth_headers,
            )
        )

        # Always inspect portal response for CAPTCHA / MFA / session expiry — never bypass.
        gate_check = self.auth.record_runtime_gate(
            platform,
            status_code=submission.http_status,
            body_text=submission.body_text,
            headers=submission.headers,
        )
        if not gate_check.can_proceed or submission.outcome in {"GATE_BLOCKED", "AUTH_REQUIRED"}:
            release_reason = "UNCERTAIN" if submission.submitted_attempt_started else "STOPPED_BEFORE_SUBMIT"
            self.bridge.release(job_id, lease.lease_id, lease.fencing_token, reason=release_reason)
            status_label = (
                gate_check.status.value
                if not gate_check.can_proceed
                else (
                    AuthStatus.AUTH_REQUIRED.value
                    if submission.outcome == "AUTH_REQUIRED"
                    else AuthStatus.BLOCKED_SECURITY_GATE.value
                )
            )
            code_label = gate_check.reason if not gate_check.can_proceed else submission.outcome
            summary.records.append(JobRunRecord(job_id, platform, "submit", status_label, code_label))
            summary.events.append(
                format_safe_event(
                    "platform_halted_runtime",
                    job_id=job_id,
                    platform=platform,
                    status=status_label,
                    gate=gate_check.gate.value if gate_check.gate is not SecurityGateKind.NONE else "NONE",
                    release_reason=release_reason,
                )
            )
            return

        if submission.pdf_sha256_echo and submission.pdf_sha256_echo.lower() != cv_pdf.sha256.lower():
            self.bridge.release(job_id, lease.lease_id, lease.fencing_token, reason="UNCERTAIN")
            summary.records.append(JobRunRecord(job_id, platform, "submit", "RECONCILIATION", "UPLOAD_HASH_MISMATCH"))
            return

        self.bridge.report_result(
            job_id,
            lease.lease_id,
            lease.fencing_token,
            lease.revision,
            outcome=submission.outcome,
            observed_at=self._now_iso(),
            receipt=submission.receipt,
            source=platform,
            application_id=pack.application_id,
        )
        self.duplicate_guard.mark_processed(job_id, lease.application_id, self.config.mode)
        self.duplicate_guard.mark_processed(job_id, None, self.config.mode)
        summary.processed += 1
        if submission.outcome == "APPLIED_CONFIRMED":
            summary.confirmed += 1
        summary.records.append(
            JobRunRecord(
                job_id=job_id,
                platform=platform,
                action="result",
                status=submission.outcome,
                receipt_kind=str((submission.receipt or {}).get("kind", "")),
                pdf_sha256=cv_pdf.sha256,
            )
        )
        summary.events.append(
            format_safe_event(
                "job_result_recorded",
                job_id=job_id,
                platform=platform,
                outcome=submission.outcome,
                pdf_bytes=cv_pdf.size_bytes,
            )
        )
