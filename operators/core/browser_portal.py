"""Fills an application form in a real browser (Playwright with the machine's Chrome).

In DRY_RUN the form is the synthetic portal on this machine and nothing else: the page of the employer is not opened,
every request to another host is cut, and names and answers are placeholders. Only the documents are the real ones, and
they stay in memory. There is no LIVE driver: that is a later step with its own approval.
"""

from __future__ import annotations

from contextlib import suppress
from types import TracebackType
from typing import Any
from urllib.parse import urlsplit

from .answers import Question, plan
from .config import OperatorMode
from .workflow import PortalSubmissionRequest, PortalSubmissionResponse

LOOPBACK = {"127.0.0.1", "localhost"}
CONTACT = {"candidate_name": "Synthetic Example Candidate", "candidate_email": "synthetic-test@example.invalid"}


class BrowserUnavailable(RuntimeError):
    """No Playwright or no browser on this machine."""


class BrowserPortalSubmitter:
    def __init__(self, base_url: str, *, timeout_ms: int = 15_000) -> None:
        if urlsplit(base_url).hostname not in LOOPBACK:
            raise ValueError("The DRY_RUN browser opens only the synthetic portal on this machine")
        self.base_url, self.timeout_ms = base_url.rstrip("/"), timeout_ms
        self._play: Any = None
        self._browser: Any = None

    def __enter__(self) -> BrowserPortalSubmitter:
        try:
            from playwright.sync_api import Error, sync_playwright
        except ImportError as exc:
            raise BrowserUnavailable("PLAYWRIGHT_MISSING") from exc
        self._play = sync_playwright().start()
        for channel in (None, "chrome"):  # Playwright's own Chromium, then the Chrome of the machine
            with suppress(Error):
                self._browser = self._play.chromium.launch(channel=channel, headless=True)
                return self
        self._play.stop()
        raise BrowserUnavailable("NO_BROWSER")

    def __exit__(self, _t: type[BaseException] | None, _e: BaseException | None, _tb: TracebackType | None) -> None:
        self._browser.close()
        self._play.stop()

    def submit(self, request: PortalSubmissionRequest) -> PortalSubmissionResponse:
        if request.mode is not OperatorMode.DRY_RUN:
            raise RuntimeError("The browser driver works in DRY_RUN only")
        context = self._browser.new_context()  # a fresh one per job: no cookie goes from one job to the next
        try:
            context.set_default_timeout(self.timeout_ms)
            context.route(
                "**/*", lambda r: r.continue_() if urlsplit(r.request.url).hostname in LOOPBACK else r.abort()
            )
            return self._fill(context.new_page(), request)
        finally:
            context.close()

    def _fill(self, page: Any, request: PortalSubmissionRequest) -> PortalSubmissionResponse:
        answer = page.goto(f"{self.base_url}/apply/{request.job_id}")
        if page.locator("[data-code=DUPLICATE_APPLICATION]").count():
            return PortalSubmissionResponse("ALREADY_APPLIED", http_status=answer.status)
        if answer.status != 200 or not page.locator("form").count():
            blocked = "AUTH_REQUIRED" if answer.status == 401 else "GATE_BLOCKED"
            return PortalSubmissionResponse(blocked, http_status=answer.status, body_text=page.content())

        fields = page.locator("[data-question]")
        labels = [
            Question(
                fields.nth(i).evaluate("e => e.closest('label').innerText").strip(),
                fields.nth(i).evaluate("e => e.required"),
            )
            for i in range(fields.count())
        ]
        todo = plan(tuple(labels), request.answers)
        if not todo.complete:
            return PortalSubmissionResponse("WAITING_USER", questions=todo.ask)
        for i, q in enumerate(labels):
            if q.label in todo.fill:
                fields.nth(i).fill(f"SIM-ANSWER:{todo.fill[q.label]}")
        for name, value in CONTACT.items():
            page.locator(f"[name={name}]").fill(value)
        cv = request.cv_pdf
        page.locator("[type=file]").set_input_files(
            {"name": cv.name, "mimeType": "application/pdf", "buffer": cv.buffer}
        )

        request.before_submit()
        # From here on an exception means "unknown", never "not sent".
        with page.expect_navigation() as answer:
            page.locator("button[type=submit]").click()
        # Chrome itself repeats a POST whose connection dropped, so an error page here can mean "the first one arrived".
        if answer.value is None or answer.value.status != 200:
            raise ConnectionError("NO_ANSWER_AFTER_SUBMIT")
        receipt = page.locator("#receipt")
        if not receipt.count():
            return PortalSubmissionResponse("SUBMITTED_UNVERIFIED", submitted_attempt_started=True)
        return PortalSubmissionResponse(
            "APPLIED_CONFIRMED",
            receipt={"id": receipt.get_attribute("data-receipt"), "kind": "SIMULATED"},
            submitted_attempt_started=True,
            pdf_sha256_echo=receipt.get_attribute("data-sha256"),
        )
