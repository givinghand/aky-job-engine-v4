"""Provider clients against recorded shapes. No live call."""

import json
import smtplib

import httpx
import pytest

from aky_job_engine.adapters import hunter
from aky_job_engine.adapters.gmail import AuthRevoked, Gmail
from aky_job_engine.adapters.storage import LocalStorage, StorageError, SupabaseStorage
from aky_job_engine.adapters.todoist import Todoist
from aky_job_engine.collectors import adzuna, jobicy, rss
from aky_job_engine.net import SourceError
from aky_job_engine.settings import Settings, config
from aky_job_engine.state.idempotency import DefiniteFailure


def web(fn):
    return httpx.Client(transport=httpx.MockTransport(fn))


class FakeSmtp:
    fail: Exception | None = None
    refuse = False
    sent: list = []

    def __init__(self, host, port, timeout):
        assert (host, port) == ("smtp.gmail.com", 465)

    def login(self, user, password):
        if self.refuse:
            raise smtplib.SMTPAuthenticationError(535, b"no")
        assert password == "abcdefghijklmnop"

    def send_message(self, m):
        if self.fail:
            raise self.fail
        self.sent.append(m)

    def quit(self):
        pass


def gmail(**kw):
    kind = type("Smtp", (FakeSmtp,), kw | {"sent": []})
    return Gmail("me@example.com", "abcd efgh ijkl mnop", smtp=kind), kind.sent


def test_gmail_send_carries_key_unicode_and_attachment():
    api, sent = gmail()
    pdf = ("CV.pdf", b"%PDF", "application/pdf")
    mid = api.send("hr@example.com", "Application — Örnek", "Merhaba ğ", "mail:live:1", files=(pdf,))
    (m,) = sent
    assert m["X-Engine-Key"] == "mail:live:1" and m["Message-ID"] == mid and m["From"] == "me@example.com"
    assert [a.get_filename() for a in m.iter_attachments()] == ["CV.pdf"]
    with pytest.raises(DefiniteFailure, match="BAD_HEADER"):
        api.send("hr@example.com\nBcc: x@example.com", "s", "b", "k")


def test_gmail_errors_tell_refused_from_unknown():
    with pytest.raises(AuthRevoked, match="PASSWORD_REFUSED"):
        gmail(refuse=True)[0].send("a@example.com", "s", "b", "k")
    with pytest.raises(DefiniteFailure):
        gmail(fail=smtplib.SMTPRecipientsRefused({}))[0].send("a@example.com", "s", "b", "k")
    with pytest.raises(RuntimeError) as e:
        gmail(fail=smtplib.SMTPServerDisconnected("gone"))[0].send("a@example.com", "s", "b", "k")
    assert not isinstance(e.value, DefiniteFailure)


def test_hunter_returns_only_verified_relevant_people():
    def person(value, position, status, sources=True):
        return {
            "value": value,
            "position": position,
            "confidence": 95,
            "verification": {"status": status},
            "sources": [{"uri": "https://x.example"}] if sources else [],
        }

    emails = [person("a@acme.example", "Talent Acquisition Partner", "valid"), person("b@acme.example", "Chef", "valid"),
              person("c@acme.example", "Recruiter", "accept_all"), person("d@other.example", "Recruiter", "valid"),
              person("e@acme.example", "Recruiter", "valid", False)]  # fmt: skip
    found = hunter.search(
        Settings(hunter_key="k"), "acme.example", web(lambda r: httpx.Response(200, json={"data": {"emails": emails}}))
    )
    assert [f.email for f in found] == ["a@acme.example"]


def test_todoist_creates_and_finds_across_pages(monkeypatch):
    monkeypatch.setenv("TODOIST_PROJECT_ID", "p")
    sent = {}

    def api(r):
        if r.method == "POST":
            sent.update(json.loads(r.content))
            return httpx.Response(200, json={"id": "9"})
        if "cursor" in r.url.params:
            return httpx.Response(
                200, json={"results": [{"id": "7", "description": "x\n\nref: k1"}], "next_cursor": None}
            )
        return httpx.Response(200, json={"results": [{"id": "6", "description": "x\n\nref: k11"}], "next_cursor": "c"})

    t = Todoist(Settings(todoist_token="t"), web(api))
    assert t.create("k1", "T", "D", 1) == "9" and sent["priority"] == 4 and "due_string" not in sent
    assert t.find("k1") == "7" and t.find("nope") is None
    assert not {"delete", "reschedule"} & set(
        dir(t)
    )  # update and close exist for platform tasks only (pipelines/manual.py)


def test_storage_is_private(tmp_path):
    with pytest.raises(StorageError):
        LocalStorage(tmp_path).put("../x", b"", "a/b")
    s = Settings(supabase_url="https://p.supabase.co", storage_credential="c")
    with pytest.raises(StorageError, match="PUBLIC"):
        SupabaseStorage(s, web(lambda r: httpx.Response(200, json={"public": True}))).ensure_private_bucket()
    seen = {}

    def sign(r):
        seen.update(json.loads(r.content))
        return httpx.Response(200, json={"signedURL": "/object/sign/x?token=t"})

    url = SupabaseStorage(s, web(sign)).signed_url("k", 999999)
    assert seen["expiresIn"] == 3600 and url.startswith("https://p.supabase.co/storage/v1/object/sign/")


@pytest.mark.parametrize(("credential", "bearer"), [("sb_" + "secret_x", False), ("eyJx", True)])
def test_storage_key_header(credential, bearer):
    seen = {}

    def api(r):
        seen.update(r.headers)
        return httpx.Response(200, json={})

    SupabaseStorage(Settings(supabase_url="https://p.supabase.co", storage_credential=credential), web(api)).put(
        "k", b"x", "a/b"
    )
    assert seen["apikey"] == credential and ("authorization" in seen) is bearer


def test_other_collectors(monkeypatch):
    job = {
        "id": 1,
        "url": "https://jobicy.com/jobs/1",
        "jobTitle": "Project Manager",
        "companyName": "A",
        "jobGeo": "EMEA",
        "jobDescription": "<p>x</p>",
        "pubDate": "2026-12-01 10:00:00",
    }
    b = jobicy.run({"id": "jobicy:remote"}, web(lambda r: httpx.Response(200, json={"jobs": [job]})))
    assert b.postings[0].location == "Remote / EMEA" and not b.complete
    with pytest.raises(SourceError, match="KEY_MISSING"):
        adzuna.run({"id": "adzuna:gb", "token": "gb"})
    monkeypatch.setitem(config("source_registry"), "allowed_hosts", ["feed.example"])
    xml = b"<rss><channel><item><title>PM</title><link>https://feed.example/1</link></item></channel></rss>"
    src = {"id": "rss:x", "url": "https://feed.example/rss", "company": "F"}
    assert rss.run(src, web(lambda r: httpx.Response(200, content=xml))).postings[0].title == "PM"


def test_doctor_reports_states_without_values(conn, monkeypatch):
    from aky_job_engine.pipelines import doctor

    monkeypatch.setenv("BACKUP_ENCRYPTION_KEY", "not-a-key")
    s = Settings(database_url="postgresql://db.example/x", hunter_key="sekret")
    out = doctor.run(conn, s, web(lambda r: httpx.Response(200 if "hunter" in r.url.host else 401, json={})))
    state = {name: st for _, name, st, _ in out}
    assert state["Supabase veritabanı"] == "DONE" and state["Gmail"] == "TODO" and state["Adzuna"] == "OPTIONAL"
    assert state["Hunter"] == "DONE" and state["BACKUP_ENCRYPTION_KEY"] == "FAIL"
    assert "sekret" not in doctor.markdown(out)


def test_no_live_todoist_task_on_sunday(conn, monkeypatch):
    from datetime import datetime

    from aky_job_engine.pipelines import manual

    monkeypatch.setenv("TODOIST_PROJECT_ID", "p")
    s = Settings(dry_run=False, todoist_token="t")
    made = []

    def api(r):
        made.append(r)
        return httpx.Response(200, json={"id": "9"})

    manual.add(conn, "k", "R", "Do", False, 1)
    t = Todoist(s, web(api))
    assert manual.sync(conn, s, t, datetime(2027, 1, 3)) == 0 and not made
    assert manual.sync(conn, s, t, datetime(2027, 1, 4)) == 1 and len(made) == 1
