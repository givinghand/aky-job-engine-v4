"""Ten invented applications through the real batch code, without the bridge, the database or any real document.

Six go through. Four go wrong on purpose: a CAPTCHA, an ended session, a question without an approved answer, and an
answer that gets lost after the submit button. `stop_after` ends the machine in the middle and starts a second one.
"""

from __future__ import annotations

import uuid
from contextlib import AbstractContextManager
from typing import Any

from .batch import BatchOperator, BatchReport
from .bridge_client import ApplicationPack, BridgeConflictError, LeaseHandle, PackFile
from .browser_portal import BrowserPortalSubmitter, BrowserUnavailable
from .form_portal import FormPortalSubmitter
from .pdf_upload import compute_sha256, generate_synthetic_v18_sized_pdf
from .synthetic_portal import SyntheticPortalServer

FAULTS = {"3": "captcha", "5": "expired", "10": "lost_answer"}
QUESTIONS: dict[str, list[dict[str, Any]]] = {
    "2": [{"label": "Current city"}, {"label": "Do you hold a drone licence?", "required": False}],
    "7": [{"label": "What is your salary expectation?"}],
}
EXPECTED = {"applied_confirmed": 6, "handoff": 3, "uncertain": 1}


class RehearsalBridge:
    """The rules of the real bridge that a batch relies on, in memory."""

    def __init__(self, jobs: int = 10) -> None:
        self.pdf = generate_synthetic_v18_sized_pdf()
        self.items: dict[int, dict[str, Any]] = {
            n: {"job_id": n, "revision": 1, "url": f"https://portal-{n}.example.invalid/jobs/{n}", "attempts": 0,
                "outcome": None, "code": "", "busy": False} for n in range(1, jobs + 1)
        }  # fmt: skip
        self.batch_id, self.resumed, self.opened, self.serial = str(uuid.uuid4()), 0, False, 0
        self.leases: dict[int, dict[str, Any]] = {}

    def doctor(self) -> dict[str, Any]:
        return {"mode": "DRY_RUN", "stopped": False}

    def open_batch(self, max_jobs: int) -> dict[str, Any]:
        del max_jobs
        left = any(i["outcome"] is None for i in self.items.values())
        self.resumed += self.opened and left
        self.opened = True
        for job, lease in list(self.leases.items()):  # the machine before this one is gone
            if lease["submitting"]:
                self._end(job, "UNCERTAIN")
            else:
                del self.leases[job]
        done = sum(i["outcome"] == "APPLIED_CONFIRMED" for i in self.items.values())
        return {"batch_id": self.batch_id, "state": "OPEN", "resumed": self.resumed, "items": [dict(i) for i in self.items.values()],
                "answers": {"current_location": "APPROVED", "salary_expectation": "ASK_OWNER"}, "by_hand": {},
                "counters": {"REAL": {"confirmed": 0}, "SIMULATED": {"confirmed": done}}}  # fmt: skip

    def pause_batch(self, batch_id: str, reason: str) -> dict[str, Any]:
        return {"batch_id": batch_id, "reason": reason}

    def _held(self, job: int, lease_id: str) -> dict[str, Any]:
        lease = self.leases.get(job)
        if lease is None or lease["id"] != lease_id:
            raise BridgeConflictError(409, "LEASE_LOST")
        return lease

    def _end(self, job: int, outcome: str | None, code: str = "") -> None:
        self.leases.pop(job, None)
        self.items[job] |= {"outcome": outcome, "code": code}

    def claim(self, job_id: int, expected_revision: int, *, batch_id: str | None = None) -> LeaseHandle:
        del batch_id
        if self.items[job_id]["outcome"] or job_id in self.leases:
            raise BridgeConflictError(409, "LEASE_HELD")
        self.serial += 1
        lease_id = str(uuid.uuid4())
        self.leases[job_id] = {"id": lease_id, "submitting": False}
        return LeaseHandle(job_id, job_id, lease_id, "", self.serial, expected_revision, "READY_TO_APPLY")

    def fetch_pack(self, job_id: int, lease_id: str, fencing_token: int, expected_revision: int) -> ApplicationPack:
        del fencing_token
        self._held(job_id, lease_id)
        cv = PackFile("cv_pdf", "synthetic_cv.pdf", compute_sha256(self.pdf), "memory")
        return ApplicationPack(job_id, job_id, expected_revision, self.items[job_id]["url"], 1, "V18", "", (cv,), "")

    def download_pack_file(self, pack_file: PackFile) -> bytes:
        del pack_file
        return self.pdf

    def submitting(self, job_id: int, lease_id: str, fencing_token: int) -> dict[str, Any]:
        del fencing_token
        self._held(job_id, lease_id)["submitting"] = True
        return {}

    def handoff(
        self,
        job_id: int,
        lease_id: str,
        fencing_token: int,
        code: str,
        questions: tuple[dict[str, str | None], ...] = (),
    ) -> dict[str, Any]:
        del fencing_token, questions
        self._held(job_id, lease_id)
        self._end(job_id, "HANDOFF", code)
        return {}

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
    ) -> dict[str, Any]:
        del fencing_token, expected_revision, observed_at, source, application_id
        sim = receipt is not None and str(receipt["id"]).startswith("SIM-")
        needs_submitting = outcome in {"APPLIED_CONFIRMED", "SUBMITTED_UNVERIFIED"}
        if (needs_submitting and not self._held(job_id, lease_id)["submitting"]) or (
            outcome == "APPLIED_CONFIRMED" and not sim
        ):
            raise BridgeConflictError(409, "SUBMITTING_NOT_ANNOUNCED")
        self._held(job_id, lease_id)
        self._end(job_id, outcome)
        return {}

    def release(
        self, job_id: int, lease_id: str, fencing_token: int, *, reason: str, code: str | None = None
    ) -> dict[str, Any]:
        del fencing_token, code
        self._held(job_id, lease_id)
        self._end(job_id, "UNCERTAIN" if reason == "UNCERTAIN" else None)
        return {}


def open_driver(
    base_url: str,
    driver: str = "auto",
    *,
    browser_channel: str = "auto",
    profile_dir: Any = None,
    headless: bool = True,
    on_manual_auth: Any = None,
) -> tuple[str, AbstractContextManager[BrowserPortalSubmitter | FormPortalSubmitter]]:
    """The browser when there is one. `browser` insists on it, `form` leaves it out."""
    if driver != "form":
        browser = BrowserPortalSubmitter(
            base_url,
            browser_channel=browser_channel,
            profile_dir=profile_dir,
            headless=headless,
            on_manual_auth=on_manual_auth,
        )
        try:
            return "browser", _Started(browser.__enter__())
        except BrowserUnavailable:
            if driver == "browser":
                raise
    return "form", FormPortalSubmitter(base_url)


class _Started(AbstractContextManager[BrowserPortalSubmitter]):
    def __init__(self, browser: BrowserPortalSubmitter) -> None:
        self.browser = browser

    def __enter__(self) -> BrowserPortalSubmitter:
        return self.browser

    def __exit__(self, *exc: Any) -> None:
        self.browser.__exit__(*exc)


def rehearse(driver: str = "auto", stop_after: int = 4) -> dict[str, Any]:
    bridge = RehearsalBridge()
    with SyntheticPortalServer() as portal:
        portal.state.faults.update(FAULTS)
        portal.state.questions.update(QUESTIONS)
        name, opened = open_driver(portal.base_url, driver)
        with opened as submitter:
            asked = iter([None] * stop_after)
            first = BatchOperator(bridge, submitter, should_stop=lambda: next(asked, "QUOTA")).run()
            second: BatchReport = BatchOperator(bridge, submitter).run()
        sent = len(portal.state.submitted_jobs)
    total = first.simulated + second.simulated
    good = (
        dict(total) == EXPECTED and first.state == "PAUSED" and second.state == "DONE" and second.resumed and sent == 7
    )
    return {
        "result": "PASS" if good else "FAIL",
        "driver": name,
        "simulated": dict(total),
        "expected": EXPECTED,
        "stopped_after": len(first.jobs),
        "then_finished": len(second.jobs),
        "pressed_twice": len(first.jobs) + len(second.jobs) - 10,
        "codes": {str(j["job_id"]): j["code"] for j in first.jobs + second.jobs if j["code"]},
        "seconds": round(first.seconds + second.seconds, 2),
        "real_applications": 0,
    }
