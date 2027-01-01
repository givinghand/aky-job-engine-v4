"""Fills an application form in a real browser (Playwright with Chrome or Microsoft Edge).

In DRY_RUN the form is the synthetic portal on this machine and nothing else: the page of the employer is not opened,
every request to another host is cut, and names and answers are placeholders. Only the documents are the real ones, and
they stay in memory. There is no LIVE driver: that is a later step with its own approval.

Supports two context modes:
- Isolated (default): fresh ephemeral browser context per job with zero cookie carryover.
- Persistent local profile (Desktop only): dedicated user-data-dir stored strictly outside the repository,
  OneDrive, and the user's personal Chrome/Edge profile, allowing local session continuity and explicit
  user-authorized manual login / MFA continuation without ever bypassing security controls.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from types import TracebackType
from typing import Any
from urllib.parse import urlsplit

from .answers import Question, plan
from .auth import AuthStatus, SecurityGateKind, detect_security_gate
from .config import OperatorMode
from .paths import ensure_safe_local_dir
from .pdf_upload import accepts_pdf_format
from .security import (
    detect_assessment_or_video,
    detect_closed_posting,
    detect_external_ats_redirect,
    sanitize_untrusted_text,
)
from .workflow import PortalSubmissionRequest, PortalSubmissionResponse

LOOPBACK = {"127.0.0.1", "localhost"}
CONTACT = {"candidate_name": "Synthetic Example Candidate", "candidate_email": "synthetic-test@example.invalid"}
SUPPORTED_BROWSER_CHANNELS = ("auto", "chrome", "edge", "msedge")


class BrowserUnavailable(RuntimeError):
    """No Playwright or no browser on this machine."""


class BrowserPortalSubmitter:
    def __init__(
        self,
        base_url: str,
        *,
        timeout_ms: int = 15_000,
        browser_channel: str = "auto",
        profile_dir: Path | None = None,
        headless: bool = True,
        on_manual_auth: Callable[[str, str, Any], bool] | None = None,
    ) -> None:
        if urlsplit(base_url).hostname not in LOOPBACK:
            raise ValueError("The DRY_RUN browser opens only the synthetic portal on this machine")
        channel = browser_channel.strip().lower()
        if channel not in SUPPORTED_BROWSER_CHANNELS:
            raise ValueError(f"Unsupported browser_channel: {browser_channel!r}")
        self.base_url = base_url.rstrip("/")
        self.timeout_ms = timeout_ms
        self.browser_channel = "msedge" if channel == "edge" else channel
        self.profile_dir = (
            ensure_safe_local_dir(profile_dir, purpose="desktop browser profile") if profile_dir is not None else None
        )
        self.headless = headless
        self.on_manual_auth = on_manual_auth
        self.launched_channel: str = ""
        self._play: Any = None
        self._browser: Any = None
        self._persistent_context: Any = None

    def _launch_attempts(self) -> tuple[tuple[str, dict[str, Any]], ...]:
        if self.browser_channel == "chrome":
            return (
                ("chrome", {"channel": "chrome", "headless": self.headless}),
                (
                    "chrome",
                    {
                        "channel": "chrome",
                        "headless": self.headless,
                        "args": ["--no-sandbox", "--disable-dev-shm-usage"],
                    },
                ),
            )
        if self.browser_channel == "msedge":
            return (
                ("msedge", {"channel": "msedge", "headless": self.headless}),
                (
                    "msedge",
                    {
                        "channel": "msedge",
                        "headless": self.headless,
                        "args": ["--no-sandbox", "--disable-dev-shm-usage"],
                    },
                ),
            )
        return (
            ("chromium", {"headless": self.headless}),
            ("chrome", {"channel": "chrome", "headless": self.headless}),
            (
                "chrome",
                {"channel": "chrome", "headless": self.headless, "args": ["--no-sandbox", "--disable-dev-shm-usage"]},
            ),
            ("msedge", {"channel": "msedge", "headless": self.headless}),
        )

    def _launch_browser(self) -> Any:
        from playwright.sync_api import Error  # type: ignore[import-not-found]

        for label, kwargs in self._launch_attempts():
            with suppress(Error):
                browser = self._play.chromium.launch(**kwargs)
                self.launched_channel = label
                return browser
        raise BrowserUnavailable("NO_BROWSER")

    def _launch_persistent_context(self) -> Any:
        from playwright.sync_api import Error  # type: ignore[import-not-found]

        assert self.profile_dir is not None  # noqa: S101
        for label, kwargs in self._launch_attempts():
            with suppress(Error):
                ctx = self._play.chromium.launch_persistent_context(str(self.profile_dir), **kwargs)
                ctx.set_default_timeout(self.timeout_ms)
                ctx.route(
                    "**/*", lambda r: r.continue_() if urlsplit(r.request.url).hostname in LOOPBACK else r.abort()
                )
                self.launched_channel = label
                return ctx
        raise BrowserUnavailable("NO_BROWSER")

    def _ensure_browser(self) -> Any:
        """Recover automatically if the browser process crashed or closed between jobs."""
        if self._browser is not None:
            connected = getattr(self._browser, "is_connected", None)
            if not callable(connected) or connected():
                return self._browser
            with suppress(Exception):
                self._browser.close()
            self._browser = None
        if self._play is None:
            raise BrowserUnavailable("BROWSER_NOT_STARTED")
        self._browser = self._launch_browser()
        return self._browser

    def _ensure_persistent_context(self) -> Any:
        """Recover automatically if a persistent local browser context crashed between jobs."""
        if self._persistent_context is not None:
            browser = getattr(self._persistent_context, "browser", None)
            connected = getattr(browser, "is_connected", None) if browser is not None else None
            if not callable(connected) or connected():
                with suppress(Exception):
                    _ = self._persistent_context.pages
                    return self._persistent_context
            with suppress(Exception):
                self._persistent_context.close()
            self._persistent_context = None
        if self._play is None:
            raise BrowserUnavailable("BROWSER_NOT_STARTED")
        self._persistent_context = self._launch_persistent_context()
        return self._persistent_context

    def __enter__(self) -> BrowserPortalSubmitter:
        try:
            from playwright.sync_api import sync_playwright  # type: ignore[import-not-found]
        except ImportError as exc:
            raise BrowserUnavailable("PLAYWRIGHT_MISSING") from exc
        self._play = sync_playwright().start()
        try:
            if self.profile_dir is not None:
                self._persistent_context = self._launch_persistent_context()
            else:
                self._browser = self._launch_browser()
        except Exception:
            self._play.stop()
            self._play = None
            raise
        return self

    def __exit__(self, _t: type[BaseException] | None, _e: BaseException | None, _tb: TracebackType | None) -> None:
        if self._persistent_context is not None:
            with suppress(Exception):
                self._persistent_context.close()
            self._persistent_context = None
        if self._browser is not None:
            with suppress(Exception):
                self._browser.close()
            self._browser = None
        if self._play is not None:
            with suppress(Exception):
                self._play.stop()
            self._play = None

    def submit(self, request: PortalSubmissionRequest) -> PortalSubmissionResponse:
        if request.mode is not OperatorMode.DRY_RUN:
            raise RuntimeError("The browser driver works in DRY_RUN only")
        if self.profile_dir is not None:
            context = self._ensure_persistent_context()
            page = context.new_page()
            try:
                return self._fill(page, request)
            finally:
                with suppress(Exception):
                    page.close()

        browser = self._ensure_browser()
        context = browser.new_context()  # a fresh one per job: no cookie goes from one job to the next
        try:
            context.set_default_timeout(self.timeout_ms)
            context.route(
                "**/*", lambda r: r.continue_() if urlsplit(r.request.url).hostname in LOOPBACK else r.abort()
            )
            return self._fill(context.new_page(), request)
        finally:
            with suppress(Exception):
                context.close()

    @staticmethod
    def _scan_questions(page: Any) -> tuple[list[Any], list[Question]]:
        fields = page.locator("[data-question]")
        count = fields.count()
        locators: list[Any] = []
        questions: list[Question] = []
        for i in range(count):
            loc = fields.nth(i)
            label = sanitize_untrusted_text(
                str(
                    loc.evaluate(
                        "e => (e.closest('label') ? e.closest('label').innerText : (e.getAttribute('aria-label') || e.name || ''))"
                    )
                ),
                max_len=500,
            )
            required = bool(loc.evaluate("e => Boolean(e.required)"))
            locators.append(loc)
            questions.append(Question(label, required))
        return locators, questions

    def _fill(self, page: Any, request: PortalSubmissionRequest) -> PortalSubmissionResponse:
        target_url = f"{self.base_url}/apply/{request.job_id}"
        answer = page.goto(target_url)
        status = answer.status if answer is not None else 0
        body_html = page.content()

        # In persistent local mode with an explicit user-authorized manual auth callback, pause for
        # human login / MFA completion (NEVER bypasses CAPTCHA/MFA automatically), then re-verify.
        if self.on_manual_auth is not None:
            auth_status, gate_kind, reason = detect_security_gate(status_code=status, body_text=body_html)
            if auth_status is AuthStatus.AUTH_REQUIRED or gate_kind is SecurityGateKind.MFA:
                if self.on_manual_auth(request.platform, reason, page):
                    answer = page.goto(target_url)
                    status = answer.status if answer is not None else 0
                    body_html = page.content()

        if page.locator("[data-code=DUPLICATE_APPLICATION]").count():
            return PortalSubmissionResponse("ALREADY_APPLIED", http_status=status, portal_code="ALREADY_APPLIED")

        if detect_closed_posting(status_code=status, body_text=body_html):
            return PortalSubmissionResponse("CLOSED", http_status=status, body_text=body_html, portal_code="JOB_CLOSED")

        ats_redirect = detect_external_ats_redirect(target_url, str(page.url), body_text=body_html)
        if ats_redirect:
            return PortalSubmissionResponse(
                "GATE_BLOCKED", http_status=status, body_text=body_html, portal_code=ats_redirect
            )

        if status != 200 or not page.locator("form").count():
            blocked = "AUTH_REQUIRED" if status == 401 else "GATE_BLOCKED"
            return PortalSubmissionResponse(blocked, http_status=status, body_text=body_html)

        assessment = detect_assessment_or_video(body_html)
        if assessment:
            return PortalSubmissionResponse(
                "GATE_BLOCKED", http_status=status, body_text=body_html, portal_code=assessment
            )

        # Verify job/form identity before filling anything.
        form_job_id = page.locator("form").first.get_attribute("data-job-id")
        if form_job_id and form_job_id.strip() != str(request.job_id):
            return PortalSubmissionResponse("GATE_BLOCKED", http_status=status, portal_code="JOB_FORM_MISMATCH")

        # Initial form interpretation
        locators, labels = self._scan_questions(page)
        todo = plan(tuple(labels), request.answers, request.owner_answered)
        if not todo.complete:
            return PortalSubmissionResponse("WAITING_USER", questions=todo.ask, portal_code="UNKNOWN_QUESTION")

        values: dict[str, str] = {}
        if request.answer_values is not None:
            names = tuple(sorted({k for k in todo.fill.values() if k in request.answers}))
            values = request.answer_values(names) if names else {}
            lacking: tuple[dict[str, str | None], ...] = tuple(
                {"question": q.label[:300], "key": todo.fill[q.label]}
                for q in labels
                if todo.fill.get(q.label) in names and todo.fill[q.label] not in values
            )
            if lacking:  # approved by name, but its value is not in the central bank: the owner fills it
                return PortalSubmissionResponse("WAITING_USER", questions=lacking, portal_code="UNKNOWN_QUESTION")

        for loc, q in zip(locators, labels, strict=True):
            if q.label in todo.fill:
                tag = str(loc.evaluate("e => e.tagName.toLowerCase()"))
                val = values.get(todo.fill[q.label], f"SIM-ANSWER:{todo.fill[q.label]}")
                if tag == "select":
                    loc.select_option(label=val)
                else:
                    loc.fill(val)

        for name, value in CONTACT.items():
            loc = page.locator(f"[name={name}]")
            if loc.count():
                loc.fill(value)

        # Re-evaluate form structure after filling (detect conditional / mutated required fields).
        post_locators, post_labels = self._scan_questions(page)
        if len(post_labels) != len(labels) or [q.label for q in post_labels] != [q.label for q in labels]:
            replan = plan(tuple(post_labels), request.answers, request.owner_answered)
            if not replan.complete:
                return PortalSubmissionResponse("WAITING_USER", questions=replan.ask, portal_code="FORM_CHANGED")
            for loc, q in zip(post_locators, post_labels, strict=True):
                if q.label in replan.fill and not str(loc.input_value()):
                    loc.fill(f"SIM-ANSWER:{replan.fill[q.label]}")

        # Validate required file format and attach in-memory PDF Buffer, then verify DOM attachment.
        cv_input = page.locator("input[type=file][name=resume_pdf]")
        if not cv_input.count():
            cv_input = page.locator("input[type=file]").first
        if not cv_input.count():
            return PortalSubmissionResponse("GATE_BLOCKED", http_status=status, portal_code="MISSING_FILE_INPUT")
        accept_attr = cv_input.get_attribute("accept")
        if not accepts_pdf_format(accept_attr):
            return PortalSubmissionResponse("GATE_BLOCKED", http_status=status, portal_code="UNSUPPORTED_FILE_FORMAT")

        cv = request.cv_pdf
        cv_input.set_input_files(cv.to_playwright_input_file())
        attached = cv_input.evaluate(
            "e => e.files && e.files.length ? {name: e.files[0].name, size: e.files[0].size} : null"
        )
        if not attached or attached.get("name") != cv.name or int(attached.get("size", -1)) != cv.size_bytes:
            return PortalSubmissionResponse("GATE_BLOCKED", http_status=status, portal_code="FILE_ATTACH_VERIFY_FAILED")

        cover_input = page.locator("input[type=file][name=cover_letter_pdf]")
        if cover_input.count() and request.cover_letter_pdf is not None:
            if not accepts_pdf_format(cover_input.get_attribute("accept")):
                return PortalSubmissionResponse(
                    "GATE_BLOCKED", http_status=status, portal_code="UNSUPPORTED_FILE_FORMAT"
                )
            cover_input.set_input_files(request.cover_letter_pdf.to_playwright_input_file())

        request.before_submit()
        # From here on an exception means "unknown", never "not sent".
        with page.expect_navigation() as nav_answer:
            page.locator("button[type=submit]").click()
        # Chrome itself repeats a POST whose connection dropped, so an error page here can mean "the first one arrived".
        if nav_answer.value is None or nav_answer.value.status != 200:
            raise ConnectionError("NO_ANSWER_AFTER_SUBMIT")
        receipt = page.locator("#receipt")
        if not receipt.count():
            return PortalSubmissionResponse("SUBMITTED_UNVERIFIED", submitted_attempt_started=True)
        return PortalSubmissionResponse(
            "APPLIED_CONFIRMED",
            receipt={"id": receipt.get_attribute("data-receipt"), "kind": "SIMULATED"},
            submitted_attempt_started=True,
            pdf_sha256_echo=receipt.get_attribute("data-sha256"),
            uploaded_filename=receipt.get_attribute("data-filename"),
        )
