import json

import pytest

from aky_job_engine.adapters.gmail import Incoming
from aky_job_engine.collectors.inbox_alerts import extract
from aky_job_engine.log import error_code, log
from aky_job_engine.net import SourceError, check_url, safe_link, to_text
from aky_job_engine.pipelines.inbox import classify
from aky_job_engine.settings import Settings


def test_html_is_reduced_to_text():
    raw = "<p>Hi<script>alert(1)</script></p><!-- hidden --><style>x</style><li>One</li>\u202eabc"
    assert to_text(raw) == "Hi\nOne\nabc"
    assert to_text("&lt;p&gt;A &amp;amp; B&lt;/p&gt;") == "A & B"


@pytest.mark.parametrize("url", ["http://api.lever.co/x", "https://evil.example/", "https://api.lever.co@evil.example/",
                                 "https://api.lever.co:8443/", "https://169.254.169.254/latest"])  # fmt: skip
def test_only_listed_hosts(url):
    with pytest.raises(SourceError):
        check_url(url)


@pytest.mark.parametrize("url", ["javascript:alert(1)", "http://x.example/a", None, "https://u:p@x.example/"])
def test_unsafe_posting_links(url):
    with pytest.raises(SourceError):
        safe_link(url)


def test_logs_drop_unlisted_fields_and_messages(capsys):
    log("x", email="person@example.com", entity_id=5)
    line = json.loads(capsys.readouterr().err)
    assert "person@example.com" not in str(line) and line["entity_id"] == 5
    assert error_code(ValueError("person@example.com failed")) == "ValueError"
    assert error_code(ValueError("HTTP_500: person@example.com")) == "HTTP_500"


def test_settings_repr_hides_secrets_and_bad_flags_are_safe(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://" + "u:hunter2@h/db")
    monkeypatch.setenv("DRY_RUN", "flase")
    s = Settings()
    assert "hunter2" not in repr(s) and s.dry_run is True


@pytest.mark.parametrize(
    ("sender", "subject", "text", "kind"),
    [
        ("mailer-daemon@googlemail.com", "Delivery Status Notification (Failure)", "", "BOUNCE"),
        ("a@x.example", "Re: Application", "Please do not contact me again.", "OPT_OUT"),
        ("a@x.example", "Re: Application", "Unfortunately we are moving on with other candidates.", "REJECTION"),
        ("a@x.example", "Re: Application", "Could we schedule an interview next week?", "INTERVIEW"),
        ("a@x.example", "Automatic reply", "I am out of office", "AUTO_REPLY"),
        (
            "a@x.example",
            "Re: Application",
            "Thanks, noted.\nOn Mon, 4 Jan 2027 at 10:00, Sam wrote:\n> would rather not hear, interview",
            "REPLY",
        ),
    ],
)
def test_inbox_classes(sender, subject, text, kind):
    assert classify(Incoming("1", "t", sender, subject, text)) == kind


def test_alert_links():
    links = extract("https://jobs.lever.co/acme/123 https://www.linkedin.com/jobs/view/1 https://example.com/logo.png")
    assert [(x.kind, x.token) for x in links] == [("lever", "acme"), ("UNKNOWN_SOURCE", "")]
