"""The daily intake (aky.discovery.v1 by Gmail or panel), the list of the day and the one notice."""

import json
from datetime import datetime

import pytest
from test_assistant import world  # noqa: F401
from test_import import TEXT, drain, job, row, send
from test_panel import ready, sign_in, tab  # noqa: F401

from aky_job_engine import database as db
from aky_job_engine.adapters.gmail import Submission
from aky_job_engine.pipelines import daily
from aky_job_engine.settings import Settings
from aky_job_engine.state.idempotency import DefiniteFailure

URL = "https://www.linkedin.com/jobs/view/4000000777"


def batch(*jobs, **more):
    return {
        "schema_version": "aky.discovery.v1",
        "batch_id": "2027-01-03-a",
        "source_agent": "gemini",
        "window_hours": 48,
        "jobs": list(jobs),
    } | more


def posting(url=URL, **more):
    return job(url, full_text=TEXT, channel="linkedin") | more


def mail(data, files=True, subject=daily.TAG + " daily", mid="m1"):
    raw = json.dumps(data)
    return Submission(
        mid,
        subject,
        "" if files else f"```json\n{raw}\n```",
        [("AKY_DISCOVERY_2027-01-03.json", raw.encode())] if files else [],
    )


class Box:
    address = "owner@example.invalid"

    def __init__(self, *mails, fail=None):
        self.mails, self.sent, self.fail = mails, [], fail

    def own(self, tag, days=3, skip=lambda _: False):
        return [m for m in self.mails if not skip(m.message_id)]

    def send(self, to, subject, body, key):
        if self.fail:
            raise self.fail
        self.sent.append((to, subject, body))


@pytest.fixture
def conn(world):  # noqa: F811
    project = world[0]
    with db.connect(Settings(database_url=project.url)) as c:
        yield c


def test_parse_refuses_what_is_not_the_contract():
    good = batch(posting())
    assert daily.parse("Merhaba\n```json\n" + json.dumps(good) + "\n```")["batch_id"] == "2027-01-03-a"
    for bad, code in (
        ("no json here", "NOT_JSON"),
        (json.dumps(good | {"schema_version": "v2"}), "BAD_SCHEMA"),
        (json.dumps(good | {"batch_id": ""}), "BAD_BATCH_ID"),
        (json.dumps(good | {"jobs": []}), "BAD_JOB_COUNT"),
        (json.dumps(batch(posting(title="a\u0000b"))), "NOT_JSON"),
        ("{" + " " * daily.MAX_BYTES + "}", "TOO_LARGE"),
    ):
        with pytest.raises(daily.Refused, match=code):
            daily.parse(bad)


def test_a_mail_is_imported_once_and_unknown_sources_are_left_out(conn):
    long = posting(
        apply_url="https://jobs.example.com/apply/7",
        education_requirements="Civil engineering degree",
        preferred_qualifications=["PMP"],
        employer_salary="",
        candidate_salary_expectation_stat="90.000 TL",
    )
    data = batch(
        long,
        posting("https://evil.example.com/job/1"),
        posting("https://www.kariyer.net/is-ilani/ornek-planlama-4000999", full_text="", description_complete=False),
        posting("https://www.linkedin.com/jobs/view/4000000778", closing_at="2020-01-01"),
    )
    got = daily.read(conn, Box(mail(data)))
    assert got == {"mails": 1, "refused": 0, "postings": 4, "new": 2}
    stored = conn.execute("select details, full_text from intake_inbox order by id").fetchall()
    assert len(stored) == 2 and stored[1]["full_text"] == ""  # a short text is kept, not dropped
    details = stored[0]["details"]
    assert details["apply_url"] == "https://jobs.example.com/apply/7" and "Civil engineering" in details["requirements"]
    assert (
        "Preferred: PMP" in details["requirements"]
        and "salary_info" not in details
        and "90.000" not in json.dumps(details)
    )
    b = conn.execute("select * from discovery_batches").fetchone()
    assert (b["via"], b["new"], b["invalid"], b["expired"], b["needs_text"]) == ("gmail", 2, 1, 1, 1)
    assert daily.read(conn, Box(mail(data)))["mails"] == 0  # the same mail
    assert daily.read(conn, Box(mail(data, files=False, mid="m2")))["new"] == 0  # the same batch again
    assert conn.execute("select count(*) as n from intake_inbox").fetchone()["n"] == 2


def test_a_refused_mail_is_recorded_and_not_read_again(conn):
    box = Box(mail({"schema_version": "x"}))
    assert daily.read(conn, box)["refused"] == 1
    assert daily.read(conn, box)["mails"] == 0
    assert conn.execute("select code from discovery_mail").fetchone()["code"] == "BAD_SCHEMA"


def test_one_notice_a_day_from_eleven(conn, world, monkeypatch):  # noqa: F811
    monkeypatch.delenv("DRY_RUN", raising=False)
    s = Settings(database_url=world[0].url)
    early, noon = datetime(2027, 1, 3, 9, tzinfo=daily.ISTANBUL), datetime(2027, 1, 3, 11, 45, tzinfo=daily.ISTANBUL)
    assert daily.ready_count(conn) == daily.summary(conn)["ready"] > 0
    box = Box()
    assert daily.notify(conn, s, box, early) == "TOO_EARLY"
    assert daily.notify(conn, s, Box(fail=DefiniteFailure("GMAIL_NETWORK")), noon) == "FAILED"
    assert daily.notify(conn, s, box, noon) == "SENT"
    assert daily.notify(conn, s, box, noon) == "ALREADY_SENT"
    ((to, _, body),) = box.sent
    assert to == box.address and daily.PANEL in body
    monkeypatch.setenv("DRY_RUN", "true")
    assert daily.notify(conn, s, box, datetime(2027, 1, 4, 12, tzinfo=daily.ISTANBUL)) == "STOPPED"


def test_panel_and_extension_see_the_same_posting(world):  # noqa: F811
    project = world[0]
    claims = project.claims()
    out = send(project, claims, [posting()])
    assert out["new"] == 1 and out["expired"] == 0
    drain(project)
    sql = "select public.aky_assistant('GET', '/v4/assistant/match', %s) as r"
    link = "https://www.linkedin.com/jobs/view/proje-muduru-4000000777?trk=abc"
    assert project.ask(sql, (json.dumps({"url": link}),), claims)[0]["r"]["body"]["job_id"]
    assert project.ask(sql, (json.dumps({"url": URL + "1"}),), claims)[0]["r"]["body"]["job_id"] is None
    items = project.ask("select public.aky_daily('{}') as r", (), claims)[0]["r"]["items"]
    mine = next(x for x in items if x["documents_ready"])
    assert mine["cv_path"].endswith(".pdf") and mine["dimensions"]
    assert row(project, "select count(*) as n from aky.daily_notices")["n"] == 0
