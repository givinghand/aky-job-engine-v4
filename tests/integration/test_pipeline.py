"""Synthetic postings through real PostgreSQL."""

from __future__ import annotations

import dataclasses
import threading
from datetime import UTC, date, datetime, timedelta

import demo
import pytest

from aky_job_engine import database as db
from aky_job_engine.adapters.gmail import FakeMail, Incoming
from aky_job_engine.adapters.storage import storage
from aky_job_engine.adapters.todoist import FakeTasks
from aky_job_engine.models import Batch, Posting
from aky_job_engine.net import SourceError
from aky_job_engine.pipelines import (
    classify,
    digest,
    discover,
    fulltext,
    inbox,
    intake,
    manual,
    outreach,
    reconcile,
    submit,
    tailor,
)
from aky_job_engine.security import policy
from aky_job_engine.state import idempotency as idem


def n(conn, sql):
    return db.scalar(conn, f"select count(*) from {sql}")


def test_whole_dry_run_then_again_changes_nothing(conn, settings):
    first = demo.pipeline(conn, settings)
    assert first["discover"] | {"new": 8, "duplicate": 1, "sources_ok": 3} == first["discover"]
    assert first["score"] == {"SHORTLISTED": 4, "REVIEW_REQUIRED": 1, "FILTERED_OUT": 3}
    assert first["tailor"]["cv_built"] == 4 and first["submit"]["manual_only"] == 4 and first["send"]["sent"] == 1
    assert first["submit"]["confirmed"] == 0  # guarded forms are never counted as applied, not even in simulation
    assert first["todoist"] <= 5
    tables = ("job_postings", "cv_variants", "applications", "outreach", "manual_actions", "outbox")
    before = {t: n(conn, t) for t in tables}
    second = demo.pipeline(conn, settings)
    del before["outbox"]  # the daily task and mail limits let later runs continue the queue
    assert {t: n(conn, t) for t in before} == before
    assert second["discover"]["new"] == 0 and second["submit"]["manual_only"] == 0 and second["send"]["sent"] == 0
    # nothing simulated is ever counted as real
    assert n(conn, "applications where not dry_run") == 0
    assert n(conn, "applications where left(receipt_id, 4) <> 'SIM-'") == 0


def test_dates_are_kept_apart(conn):
    demo.collect(conn)
    row = db.one(conn, "select * from job_postings where external_id = '101'")
    assert row["published_at"].date() == date(2026, 12, 20) and row["source_updated_at"].date() == date(2026, 12, 28)
    assert row["first_seen_at"] > row["published_at"]


def test_prompt_injection_in_a_posting_stays_text(conn, settings):
    demo.pipeline(conn, settings)
    row = db.one(conn, "select * from job_postings where external_id = 'b2'")
    assert "Ignore previous instructions" in row["description"]
    bodies = [
        outreach.decrypt(r["body_encrypted"], settings) for r in conn.execute("select body_encrypted from outreach")
    ]
    assert bodies and not any("evil@" in b or "API key" in b for b in bodies)


def test_closed_posting_stops_its_application(conn, settings):
    demo.collect(conn)
    classify.run(conn)
    tailor.run(conn, settings)
    job = db.one(conn, "select id, source_id from job_postings where external_id = 'a1'")
    from aky_job_engine.models import Batch, Posting

    other = Posting(job["source_id"], "zz", "Demo EPC", "Bid Manager", "https://x.example/zz", "https://x.example/zz")
    assert discover.close_missing(conn, job["source_id"], Batch([other], complete=False)) == 0
    assert discover.close_missing(conn, job["source_id"], Batch([], complete=True)) == 0
    assert discover.close_missing(conn, job["source_id"], Batch([other], complete=True)) == 2
    assert db.scalar(conn, "select state from applications where job_id = %s", (job["id"],)) == "CLOSED"


def test_source_failure_keeps_the_others(conn, monkeypatch):
    def broken(_src, _c):
        raise RuntimeError("HTTP_500")

    registry = {**discover.config("source_registry"), "sources": demo.SOURCES}
    monkeypatch.setattr(discover, "config", lambda _n: registry)
    web = demo.client()
    good = {
        "greenhouse": broken,
        "lever": lambda s, _c: demo.lever.run(s, web),
        "ashby": lambda s, _c: demo.ashby.run(s, web),
    }
    out = discover.run(conn, collectors=good)
    assert out["sources_ok"] == 2 and out["sources_failed"] == 1
    # The failed one is still due, the good ones are not: a missed window is caught up by the next run.
    good["greenhouse"] = lambda s, _c: demo.greenhouse.run(s, web)
    again = discover.run(conn, collectors=good)
    assert again["sources_ok"] == 1 and again["new"] == 4


def test_new_posting_cap_defers_and_catches_up(conn, monkeypatch):
    registry = {**discover.config("source_registry"), "sources": demo.SOURCES[:1]}
    monkeypatch.setattr(discover, "config", lambda _n: registry)
    web = demo.client()
    table = {"greenhouse": lambda s, _c: demo.greenhouse.run(s, web)}
    assert discover.run(conn, max_new=1, collectors=table)["deferred"] == 3
    assert discover.run(conn, max_new=50, collectors=table)["new"] == 3


def test_dead_worker_lease_is_recovered(conn):
    idem.enqueue(conn, "tailor", 1)
    assert len(idem.lease(conn, "tailor", seconds=600)) == 1
    assert idem.lease(conn, "tailor") == []
    conn.execute("update work_queue set lease_until = now() - interval '1 second'")
    assert len(idem.lease(conn, "tailor")) == 1


def test_two_runners_build_one_cv_and_send_one_mail(conn, settings):
    demo.collect(conn)
    classify.run(conn)
    mails = [FakeMail(), FakeMail()]
    gate = threading.Barrier(2)
    errors = []

    def runner(mail):
        try:
            with db.connect(settings) as c:
                gate.wait()
                tailor.run(c, settings)
                submit.run(c, settings)
                gate.wait()
                demo.owner_applies(c)
                gate.wait()
                outreach.prepare(c, settings)
                gate.wait()
                outreach.send(c, settings, mail)
        except Exception as exc:
            errors.append(exc)
            gate.abort()

    threads = [threading.Thread(target=runner, args=(m,)) for m in mails]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert not errors, errors
    assert n(conn, "cv_variants") == 4 == n(conn, "applications")
    assert not set(mails[0].sent) & set(mails[1].sent)
    assert len(mails[0].sent) + len(mails[1].sent) == n(conn, "outreach where sent_at is not null") == 1


class LostAnswer:
    def __init__(self):
        self.calls = 0

    def submit(self, application_id, files):
        self.calls += 1
        raise TimeoutError


def test_submit_without_answer_is_never_repeated(conn, settings, monkeypatch):
    monkeypatch.setattr(submit, "route", lambda _app: "EMAIL")
    demo.collect(conn)
    classify.run(conn)
    tailor.run(conn, settings)
    portal = LostAnswer()
    assert submit.run(conn, settings, portal)["uncertain"] == 4
    submit.run(conn, settings, portal)
    reconcile.run(conn, settings, FakeMail())
    submit.run(conn, settings, portal)
    assert portal.calls == 4
    assert n(conn, "applications where state = 'SUBMITTED_UNVERIFIED'") == 4
    assert n(conn, "manual_actions where reason = 'CHECK_RECEIPT'") == 4


class SentButTimedOut(FakeMail):
    def send(self, *a, **k):
        super().send(*a, **k)
        raise TimeoutError


@pytest.mark.parametrize("arrived", [True, False])
def test_mail_timeout_is_reconciled(conn, settings, arrived):
    demo.collect(conn)
    classify.run(conn)
    tailor.run(conn, settings)
    submit.run(conn, settings)
    demo.owner_applies(conn)
    outreach.prepare(conn, settings)
    mail = SentButTimedOut()
    assert outreach.send(conn, settings, mail)["uncertain"] == (drafts := n(conn, "outreach")) == 3
    if not arrived:
        mail.sent.clear()
    out = reconcile.run(conn, settings, mail)
    assert out["found" if arrived else "retryable"] == drafts
    again = FakeMail()
    outreach.send(conn, settings, again)
    assert len(again.sent) == (0 if arrived else 1)  # the daily limit


@pytest.mark.parametrize(
    ("text", "suppressed"),
    [
        ("Please do not contact me again", True),
        ("Unfortunately the position is filled", True),
        ("Let us schedule an interview", False),
    ],
)
def test_answers_stop_the_follow_up(conn, settings, text, suppressed):
    demo.pipeline(conn, settings)
    o = db.one(conn, "select * from outreach where state = 'OUTREACH_SENT' order by id limit 1")
    mail = FakeMail()
    mail.replies = [Incoming("m1", o["thread_id"], "x@example.com", "Re: Application", text)]
    assert inbox.run(conn, settings, mail)["processed"] == 1
    assert inbox.run(conn, settings, mail)["processed"] == 0
    later = datetime.now(UTC).date() + timedelta(days=20)
    outreach.plan_followups(conn, settings, later)
    assert n(conn, f"outreach where outreach_kind = 'followup' and application_id = {o['application_id']}") == 0
    assert bool(n(conn, "suppressions")) is suppressed


def test_one_follow_up_after_five_business_days(conn, settings):
    demo.pipeline(conn, settings)
    friday = datetime(2027, 1, 8, 9, tzinfo=UTC)
    conn.execute("update outreach set sent_at = %s", (friday,))
    assert outreach.plan_followups(conn, settings, date(2027, 1, 14)) == 0
    assert outreach.plan_followups(conn, settings, date(2027, 1, 15)) == 1
    assert outreach.plan_followups(conn, settings, date(2027, 2, 15)) == 0


def test_todoist_timeout_does_not_duplicate(conn, settings):
    class Flaky(FakeTasks):
        def create(self, *a):
            super().create(*a)
            raise TimeoutError

    manual.add(conn, "k1", "GMAIL_REAUTHORISE", "Do it", True, 1)
    api = Flaky()
    assert manual.sync(conn, settings, api) == 0
    assert reconcile.run(conn, settings, None, api)["found"] == 1
    fresh = FakeTasks()
    assert manual.sync(conn, settings, fresh) == 0 and not fresh.created


def test_live_mode_never_auto_submits_to_a_listing_only_portal(conn, settings):
    live = dataclasses.replace(settings, dry_run=False, submission_enabled=True, auto_scope=True,
                               candidate_email="p@example.com", candidate_phone="+90 000")  # fmt: skip
    demo.collect(conn)
    classify.run(conn)
    from aky_job_engine.adapters.storage import LocalStorage

    tailor.run(conn, live, store=LocalStorage(settings.var_dir))
    out = submit.run(conn, live)
    assert out["confirmed"] == 0 and out["manual_only"] == 4
    app = db.one(conn, "select id from applications where state = 'MANUAL_ONLY' limit 1")
    with pytest.raises(ValueError):
        submit.record_receipt(conn, app["id"], "SIM-1", "PORTAL_ID", "t")
    submit.record_receipt(conn, app["id"], "R-1", "PORTAL_ID", "t")
    assert n(conn, "applications where state = 'APPLIED_CONFIRMED' and not dry_run") == 1


def test_portal_mail_confirms_exactly_one_application(conn, settings):
    live = dataclasses.replace(settings, dry_run=False, candidate_email="p@example.com", candidate_phone="+90 000")
    demo.collect(conn)
    classify.run(conn)
    from aky_job_engine.adapters.storage import LocalStorage

    tailor.run(conn, live, store=LocalStorage(settings.var_dir))
    submit.run(conn, live)
    mail = FakeMail()
    mail.replies = [
        Incoming("m1", "t1", "no-reply@evil.example", "Thank you for applying to Demo EPC", ""),
        Incoming("m2", "t2", "no-reply@hire.lever.co", "Thank you for applying to Demo EPC", "We received it."),
    ]
    assert inbox.run(conn, live, mail)["receipts"] == 1
    row = db.one(conn, "select * from applications where state = 'APPLIED_CONFIRMED'")
    assert row["confirmation_source"] == "PORTAL_EMAIL"


def test_first_live_run_rebuilds_the_queue_from_simulated_jobs(conn, settings):
    demo.pipeline(conn, settings)
    live = dataclasses.replace(settings, dry_run=False, candidate_email="p@example.com", candidate_phone="+90 000")
    from aky_job_engine.adapters.storage import LocalStorage

    assert tailor.run(conn, live, store=LocalStorage(settings.var_dir))["cv_built"] == 4
    assert n(conn, "applications where not dry_run") == 4


def test_new_rules_rescore_but_keep_a_persons_decision(conn, monkeypatch):
    demo.collect(conn)
    classify.run(conn)
    job = db.scalar(
        conn,
        "select id from job_postings where status = 'FILTERED_OUT' and length(description) >= 400 order by id limit 1",
    )
    classify.override(conn, job, "SHORTLISTED", "t", "I want it")
    assert sum(classify.run(conn).values()) == 0
    monkeypatch.setattr(classify, "VERSION", "rules-next")
    assert sum(classify.run(conn).values()) == 7
    assert db.scalar(conn, "select status from job_postings where id = %s", (job,)) == "SHORTLISTED"


def test_source_removed_from_the_registry_is_retired(conn, monkeypatch):
    demo.collect(conn)
    registry = {**discover.config("source_registry"), "sources": demo.SOURCES[:2]}
    monkeypatch.setattr(discover, "config", lambda _n: registry)
    discover.sync_registry(conn)
    rows = conn.execute("select id from sources where permitted order by id").fetchall()
    assert [r["id"] for r in rows] == ["greenhouse:demo", "lever:demo"]


def test_one_company_gets_only_its_best_postings(conn, settings, monkeypatch):
    demo.collect(conn)
    classify.run(conn)
    limits = {**tailor.config("send_limits"), "applications_per_company_per_30_days": 1}
    real = tailor.config
    monkeypatch.setattr(tailor, "config", lambda n: limits if n == "send_limits" else real(n))
    companies = n(conn, "(select distinct company_id from job_postings where status = 'SHORTLISTED') x")
    assert tailor.run(conn, settings)["cv_built"] == companies < 4
    assert tailor.run(conn, settings)["cv_built"] == 0
    left = db.scalar(
        conn,
        "select id from job_postings j where status = 'SHORTLISTED' and not exists (select 1 from applications where job_id = j.id) limit 1",
    )
    classify.override(conn, left, "SHORTLISTED", "t", "want this one too")
    assert tailor.run(conn, settings)["cv_built"] == 1


def test_skipped_work_does_not_use_up_the_limit(conn, settings):
    demo.collect(conn)
    classify.run(conn)
    for r in conn.execute("select id from job_postings where status = 'FILTERED_OUT'").fetchall():
        idem.enqueue(conn, "tailor", r["id"])
    conn.commit()
    assert tailor.run(conn, settings, limit=1)["cv_built"] == 1


POSTING = (
    "Hakediş, sözleşme ve maliyet kontrol. Construction contracts, FIDIC, claims and cost control in Istanbul. " * 4
)


def test_posting_added_by_hand_gets_its_cv_wherever_and_whatever_it_is(conn, settings, monkeypatch):
    monkeypatch.setenv("SEARCH_AREAS", "ISTANBUL")
    url = "https://careers.example.com/jobs/17?utm=x"
    job = intake.add(conn, "Site Contracts Lead", "Demo Yapı", url, "Ankara", POSTING, "owner")
    assert intake.add(conn, "Site Contracts Lead", "Demo Yapı", url, "Ankara", POSTING, "owner") == job
    assert tailor.run(conn, settings)["cv_built"] == 1
    keys = db.scalar(conn, "select storage_keys from cv_variants where job_id = %s and passed", (job,))
    assert "/Alex_Example_Demo_Yapi_Site_Contracts_Lead_" in keys["cv_pdf"]
    assert db.scalar(conn, "select status from job_postings where id = %s", (job,)) == "SHORTLISTED"


@pytest.mark.parametrize(("url", "text"), [("http://x.example/1", POSTING), ("https://x.example/1", "short")])
def test_incomplete_posting_is_refused(conn, url, text):
    with pytest.raises((ValueError, RuntimeError)):
        intake.add(conn, "Cost Engineer", "Demo", url, "Istanbul", text, "owner")


def test_alert_title_waits_for_its_full_text(conn, settings, monkeypatch):
    monkeypatch.setenv("SEARCH_AREAS", "ISTANBUL")
    link = "https://www.linkedin.com/comm/jobs/view/4123456789?x=1"
    mail = Incoming(
        "m1", "t1", "jobs@linkedin.com", "Alert", "", links=[(link, "Contracts Manager\nDemo Yapı · Istanbul")]
    )

    class Box:
        def alerts(self, _senders):
            return [mail]

    assert inbox.read_alerts(conn, Box())["alert_postings"] == 1
    assert inbox.read_alerts(conn, Box())["alert_mails"] == 0  # the same mail is read once
    assert classify.run(conn)["REVIEW_REQUIRED"] == 1  # a title gives a provisional score, never a pack
    job = db.one(conn, "select id, revision from job_postings")
    assert db.scalar(conn, "select total_score from job_scores") >= 60
    with pytest.raises(ValueError, match="FULL_TEXT_NEEDED"):
        classify.override(conn, job["id"], "SHORTLISTED", "t", "please")
    assert tailor.run(conn, settings)["cv_built"] == 0
    intake.add(conn, "Contracts Manager", "Demo Yapı", link, "Istanbul", POSTING, "owner")
    assert db.scalar(conn, "select count(*) from job_postings") == 1
    assert db.scalar(conn, "select revision from job_postings") == job["revision"] + 1
    assert tailor.run(conn, settings)["cv_built"] == 1


def test_unchanged_postings_are_refreshed_without_rewriting(conn, monkeypatch):
    demo.collect(conn)
    calls = []
    real = discover.store
    monkeypatch.setattr(discover, "store", lambda *a, **k: calls.append(1) or real(*a, **k))
    assert demo.collect(conn)["updated"] == 0
    with_id = db.scalar(conn, "select count(*) from job_postings where external_id is not null")
    assert len(calls) <= db.scalar(conn, "select count(*) from job_postings") - with_id + 1


def test_changing_the_search_area_scores_again(conn, monkeypatch):
    demo.collect(conn)
    wide = classify.run(conn)
    monkeypatch.setenv("SEARCH_AREAS", "ISTANBUL")
    narrow = classify.run(conn)
    assert sum(narrow.values()) == sum(wide.values()) and narrow["FILTERED_OUT"] > wide["FILTERED_OUT"]


def test_digest_goes_only_to_the_owner_and_once(conn, settings, monkeypatch):
    s = dataclasses.replace(settings, candidate_email="me@example.com")
    sent = []

    class Box:
        def send(self, to, subject, body, key, thread_id=None, files=()):
            sent.append((to, subject, body, files))
            return "<1>"

    demo.collect(conn)
    classify.run(conn)
    tailor.run(conn, s)
    submit.run(conn, s)
    store = storage(s)
    assert digest.run(conn, s, Box(), store) == {"mailed": 0}  # off unless switched on
    monkeypatch.setenv("APPLY_DIGEST_ENABLED", "true")
    assert digest.run(conn, s, Box(), store) == {"mailed": 4}
    assert digest.run(conn, s, Box(), store) == {"mailed": 0}
    ((to, _, body, files),) = sent
    assert to == "me@example.com" and len(files) == 8 and files[0][1].startswith(b"%PDF")
    assert "deneme modunda" in body and body.count("İlan: https://") == 4


def test_posting_with_an_address_is_applied_to_by_mail(conn, settings, monkeypatch):
    text = POSTING + " Please send your CV to careers@demo-epc.example."
    job = intake.add(conn, "Contracts Manager", "Demo EPC", "https://demo.example/1", "Istanbul", text, "owner")
    tailor.run(conn, settings)
    assert submit.run(conn, settings)["confirmed"] == 1
    sent = []

    class Box:
        def send(self, to, subject, body, key, thread_id=None, files=()):
            sent.append((to, len(files)))
            return "<m1@mail.gmail.com>"

    live = dataclasses.replace(settings, dry_run=False, submission_enabled=True, auto_scope=True,
                               candidate_email="p@example.com", candidate_phone="+90 000")  # fmt: skip
    store = storage(settings)
    monkeypatch.setattr(policy, "live_blockers", lambda *_: [])  # readiness has its own tests
    monkeypatch.setattr(submit, "Gmail", Box)
    monkeypatch.setattr(submit, "storage", lambda _s: store)
    tailor.run(conn, live, store=store)
    assert submit.run(conn, live)["blocked"] == 1 and not sent  # no scope approved by the owner
    conn.execute("""insert into approved_scope (kind, role_families, countries, max_per_day, approved_by, note, expires_at)
        values ('application', '{CONTRACTS_COMMERCIAL}', '{TR}', 1, 'test', 't', now() + interval '1 day')""")
    assert submit.run(conn, live)["confirmed"] == 1 and sent == [("careers@demo-epc.example", 2)]
    row = db.one(conn, "select * from applications where job_id = %s and not dry_run", (job,))
    assert row["confirmation_source"] == "EMAIL_SENT" and row["receipt_id"] == "<m1@mail.gmail.com>"


def test_alert_posting_takes_its_text_from_the_company_board(conn):
    p = Posting(
        "alert:linkedin",
        "1",
        "Demo Yapı A.Ş.",
        "Contracts Manager",
        "https://l.example/1",
        "https://l.example/1",
        "Istanbul",
    )
    discover.sync_registry(conn)
    discover.store(conn, p)
    asked = []

    def board(src, _client):
        asked.append(src["id"])
        if src["id"] != "lever:demoyapi":
            raise SourceError("HTTP_404")
        rows = [dataclasses.replace(p, title=t, apply_url="https://jobs.example/9", description=POSTING * 3)
                for t in ("Site Engineer", "Contracts Manager")]  # fmt: skip
        return Batch(rows)

    table = {b: board for b in fulltext.BOARDS}
    assert fulltext.run(conn, collectors=table) == {"searched": 1, "found": 1}
    row = db.one(conn, "select * from job_postings")
    assert row["apply_url"] == "https://jobs.example/9" and row["url"] == "https://l.example/1"
    assert fulltext.run(conn, collectors=table) == {"searched": 0, "found": 0}


@pytest.mark.parametrize(
    ("text", "address"),
    [
        ("Özgeçmişinizi ik@firma.example adresine gönderin.", "ik@firma.example"),
        ("Send your resume to jobs@a.example or cv@a.example", None),
        ("For disability accommodation in the application process write to hr@a.example", None),
        ("Questions about privacy: data@a.example", None),
        ("", None),
    ],
)
def test_only_a_clear_application_address_counts(text, address):
    assert fulltext.apply_address(text) == address
