import imaplib
from email.message import EmailMessage

import httpx
import pytest

from aky_job_engine.adapters.gmail import AuthRevoked, Gmail
from aky_job_engine.collectors import smartrecruiters
from aky_job_engine.collectors.inbox_alerts import job_ref, postings, unwrap

SRC = {"id": "smartrecruiters:Demo", "token": "Demo", "company": "Demo", "country": "tr"}


def test_smartrecruiters_reads_details_only_for_relevant_titles():
    asked = []

    def answer(request):
        asked.append(request.url.path)
        if request.url.path.endswith("/postings"):
            assert request.url.params["country"] == "tr"
            place = {"city": "Avcılar", "region": "İstanbul", "country": "tr", "hybrid": True}
            rows = [
                {"id": "1", "name": "Cost Engineer", "location": place, "releasedDate": "2026-12-11T12:28:24.827Z"},
                {"id": "2", "name": "Nurse", "location": place},
            ]
            return httpx.Response(200, json={"totalFound": 2, "content": rows})
        sections = {"jobDescription": {"text": "<p>Cost control</p>"}, "videos": {}}
        return httpx.Response(
            200,
            json={
                "jobAd": {"sections": sections},
                "postingUrl": "https://jobs.smartrecruiters.com/Demo/1-cost-engineer",
            },
        )

    batch = smartrecruiters.run(SRC, httpx.Client(transport=httpx.MockTransport(answer)))
    first, second = batch.postings
    assert batch.complete and len(asked) == 2
    assert (first.location, first.description, first.workplace_type) == (
        "Avcılar, İstanbul, Türkiye",
        "Cost control",
        "hybrid",
    )
    assert first.url.endswith("1-cost-engineer") and second.description == ""


def test_job_links_are_cleaned_and_foreign_hosts_ignored():
    assert job_ref("https://www.linkedin.com/comm/jobs/view/4123456789?trackingId=x&refId=y")[:3] == (
        "alert:linkedin",
        "4123456789",
        "https://www.linkedin.com/jobs/view/4123456789",
    )
    assert job_ref("https://www.kariyer.net/is-ilani/demo-insaat-planlama-muhendisi-3987654?utm=1")[:3] == (
        "alert:kariyer.net",
        "3987654",
        "https://www.kariyer.net/is-ilani/demo-insaat-planlama-muhendisi-3987654",
    )
    for url in (
        "https://linkedin.com.evil.example/jobs/view/4123456789",
        "http://www.linkedin.com/jobs/view/4123456789",
        "https://www.linkedin.com/feed/",
    ):
        assert job_ref(url) is None


class FakeImap:
    """Answers like Gmail: a Turkish account, attributes around the message literal."""

    raw = b""
    asked: list = []

    def __init__(self, host, port, timeout):
        pass

    def login(self, user, password):
        if password != "pw":
            raise imaplib.IMAP4.error("no")

    def list(self):
        return "OK", [
            b'(\\HasNoChildren) "/" "INBOX"',
            b'(\\All \\HasNoChildren) "/" "[Gmail]/T&APw-m Postalar"',
            b'(\\HasNoChildren \\Sent) "/" "[Gmail]/G&APY-nderilmi&AV8- Postalar"',
        ]

    def select(self, name, readonly=False):
        assert readonly
        self.asked.append(name)
        return "OK", [b"1"]

    def uid(self, command, *args):
        self.asked.append(args)
        if command == "SEARCH":
            return "OK", [b"7"]
        assert "BODY.PEEK" in args[1] or "BODY" not in args[1]
        return "OK", [(b"1 (X-GM-THRID 22 X-GM-MSGID 33 UID 7 BODY[] {9}", self.raw), b")"]


def test_alert_mail_links_become_postings():
    html = (
        '<a href="https://www.linkedin.com/comm/jobs/view/4123456789?a=1&amp;b=2"><img></a>'
        '<a href="https://www.linkedin.com/comm/jobs/view/4123456789">Contracts Manager<br>Demo Yapı · Istanbul, Türkiye</a>'
        '<a href="https://www.linkedin.com/comm/jobs/view/4123456789">View job</a>'
        '<a href="https://www.kariyer.net/is-ilani/demo-insaat-planlama-muhendisi-3987654">İlanı incele</a>'
        '<a href="https://www.linkedin.com/comm/feed">Home</a>'
    )
    mime = EmailMessage()
    mime["From"], mime["Subject"] = "LinkedIn <jobs@linkedin.com>", "Yeni ilanlar"
    mime.set_content("Yeni ilanlar")
    mime.add_alternative(html, subtype="html")
    kind = type("Imap", (FakeImap,), {"raw": mime.as_bytes(), "asked": []})
    mail = Gmail("me@example.com", "pw", imap=kind)
    (m,) = mail.alerts(("linkedin.com",))
    assert (m.message_id, m.thread_id, m.sender) == ("33", "22", "jobs@linkedin.com")
    assert kind.asked[0] == '"[Gmail]/T&APw-m Postalar"' and "from:(linkedin.com)" in kind.asked[1][2]
    assert mail.thread_of("<x@mail.gmail.com>") == "22"
    with pytest.raises(AuthRevoked):
        Gmail("me@example.com", "wrong", imap=kind).check()
    found = {p.source_id: p for p in postings(m.links, m.text)}
    a, b = found["alert:linkedin"], found["alert:kariyer.net"]
    assert (a.title, a.company, a.location) == ("Contracts Manager", "Demo Yapı", "Istanbul, Türkiye")
    assert b.title == "Demo Insaat Planlama Muhendisi" and b.company == "Şirket ilanda (kariyer.net)"


def test_kariyer_redirects_are_read_only_for_postings():
    asked = []

    def answer(request):
        asked.append(request.url.path)
        return httpx.Response(
            302, headers={"location": "https://www.kariyer.net/is-ilani/demo-sozlesme-uzmani-4567890?x=1"}
        )

    base = "https://link.kariyer.net/a/b/c/"
    links = [(base + "1", "Sözleşme Uzmanı\nDemo A.Ş."), (base + "2", "Abonelikten ayrıl"), (base + "3", "Hemşire")]
    with httpx.Client(transport=httpx.MockTransport(answer)) as web:
        out = unwrap(links, lambda t: t.startswith("Sözleşme"), web)
    assert asked == ["/a/b/c/1"] and [x[1] for x in out] == ["Sözleşme Uzmanı\nDemo A.Ş.", "Abonelikten ayrıl"]
    assert postings(out, "")[0].external_id == "4567890"
