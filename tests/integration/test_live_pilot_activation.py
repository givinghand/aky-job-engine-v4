"""Integration tests for Remote LIVE pilot activation fixes (all synthetic, zero real sending)."""

from __future__ import annotations

import dataclasses

import demo
import pytest

from aky_job_engine import cli
from aky_job_engine import database as db
from aky_job_engine.adapters.storage import storage
from aky_job_engine.adapters.todoist import FakeTasks
from aky_job_engine.pipelines import (
    archive,
    channels,
    classify,
    cleanup,
    intake,
    manual,
    readiness,
    reconcile,
    submit,
    tailor,
)
from aky_job_engine.security import policy
from aky_job_engine.state.transitions import transition

pytestmark = pytest.mark.requires_postgres

POSTING = (
    "Hakediş, sözleşme ve maliyet kontrol. EPC construction and infrastructure contracts, FIDIC, Primavera P6, claims and cost control. "
    * 4
)


def test_scoped_answer_and_core_readiness_isolation(conn, settings):
    channels.sync_answers(conn)
    # All 5 missing initially -> browser reports ANSWERS_MISSING, api_submission does not.
    before = readiness.record(
        conn, dataclasses.replace(settings, dry_run=False, submission_enabled=True, auto_scope=True)
    )
    assert "ANSWERS_MISSING" in before["browser"]
    assert "ANSWERS_MISSING" not in before["api_submission"]

    # Provide only universal core answers (relocation, notice_period) and a country-scoped work permit answer.
    conn.execute("select save_scoped_answer('relocation', 'YES', 'default')")
    conn.execute("select save_scoped_answer('notice_period', '0 days', 'default')")
    conn.execute(
        "select save_scoped_answer('work_authorization_outside_turkiye', 'No, willing to obtain permit', 'country:EU')"
    )
    conn.commit()

    synced = channels.sync_answers(conn)
    assert synced["approved"] >= 6
    after = readiness.record(
        conn, dataclasses.replace(settings, dry_run=False, submission_enabled=True, auto_scope=True)
    )
    assert "ANSWERS_MISSING" not in after["browser"]
    assert "NO_PERMITTED_PORTAL" in after["browser"]


def test_missing_foreign_answer_blocks_only_foreign_application(conn, settings):
    tr_job = intake.add(
        conn,
        "Contracts Manager",
        "Demo Istanbul EPC",
        "https://demo-tr.example/1",
        "Istanbul, Türkiye",
        POSTING + " Apply to careers@demo-tr.example.",
        "owner",
    )
    eu_job = intake.add(
        conn,
        "Project Controls Manager",
        "Demo Berlin EPC",
        "https://demo-eu.example/1",
        "Berlin, Germany",
        POSTING + " Apply to careers@demo-eu.example.",
        "owner",
    )
    live = dataclasses.replace(
        settings,
        dry_run=False,
        candidate_email="p@example.invalid",
        candidate_phone="+90 000",
    )
    store = storage(settings)
    tailor.run(conn, live, store=store)
    out = submit.hand_out(conn, live)
    assert out["waiting_answer"] == 1
    tr_state = db.scalar(conn, "select state from applications where job_id = %s and not dry_run", (tr_job,))
    eu_state = db.scalar(conn, "select state from applications where job_id = %s and not dry_run", (eu_job,))
    assert tr_state == "SUBMIT_READY"
    assert eu_state == "WAITING_USER_ANSWER"


def test_cv_archive_email_disabled_sends_no_owner_mail_and_deletes_nothing(conn, settings):
    demo.collect(conn)
    classify.run(conn)
    s = dataclasses.replace(settings, candidate_email="me@example.invalid", candidate_phone="+90 000")
    tailor.run(conn, s)
    submit.run(conn, s)
    app_id = db.scalar(conn, "select id from applications order by id limit 1")
    conn.execute("update applications set dry_run = false where id = %s", (app_id,))
    transition(conn, "applications", app_id, "SUBMITTED_UNVERIFIED")
    transition(conn, "applications", app_id, "APPLIED_CONFIRMED", receipt_id="R-99", confirmation_source="EMAIL_SENT")
    conn.execute("update manual_actions set resolved_at = now() where application_id = %s", (app_id,))
    conn.commit()

    class ExplodingMail:
        def send(self, *_a, **_kw):
            raise AssertionError("Owner archive email must not be sent when CV_ARCHIVE_EMAIL_ENABLED=false")

        def find_sent(self, *_a, **_kw):
            return None

    store = storage(s)
    files_before = set(store.sizes("jobs"))
    real_no_mail = dataclasses.replace(s, dry_run=False, cv_delete=True, cv_archive_email=False)
    out = cleanup.run(conn, real_no_mail, store, mail=ExplodingMail())  # type: ignore[arg-type]
    assert out["archive"] == {"verified": 0, "waiting": 1, "failed": 0}
    assert out["deleted"]["files"] == 0
    assert set(store.sizes("jobs")) == files_before
    # Direct archive.run call also sends nothing.
    assert archive.run(conn, real_no_mail, store, ExplodingMail()) == {"verified": 0, "waiting": 1, "failed": 0}  # type: ignore[arg-type]


def test_owner_email_notifications_disabled_suppresses_to_owner(conn, settings, monkeypatch):
    demo.pipeline(conn, settings)
    conn.commit()
    monkeypatch.setenv("DATABASE_URL", settings.database_url)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("CANDIDATE_EMAIL", "me@example.invalid")
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "x")
    monkeypatch.setenv("OWNER_EMAIL_NOTIFICATIONS_ENABLED", "false")

    def boom(*_a, **_kw):
        raise AssertionError("Routine owner email must not be sent when OWNER_EMAIL_NOTIFICATIONS_ENABLED=false")

    monkeypatch.setattr("aky_job_engine.adapters.gmail.Gmail.send", boom)
    assert cli.main(["queue"]) == 0


def test_email_application_verifies_sent_folder_and_reconciles_without_resend(conn, settings, monkeypatch):
    text = POSTING + " Send your CV to jobs@demo-epc.example."
    job = intake.add(conn, "Contracts Manager", "Demo EPC", "https://demo-epc.example/1", "Istanbul", text, "owner")
    store = storage(settings)
    live = dataclasses.replace(
        settings,
        dry_run=False,
        submission_enabled=True,
        auto_scope=True,
        candidate_email="p@example.invalid",
        candidate_phone="+90 000",
    )
    conn.execute(
        """insert into approved_scope (kind, role_families, countries, max_per_day, approved_by, note, expires_at)
           values ('application', '{CONTRACTS_COMMERCIAL}', '{TR}', 1, 'test', 'pilot', now() + interval '1 day')"""
    )
    conn.commit()
    tailor.run(conn, live, store=store)

    class DelayedSentMail:
        sent_calls = 0
        visible_in_sent = False

        def send(self, to, subject, body, key, thread_id=None, files=()):
            DelayedSentMail.sent_calls += 1
            return "<msg-123@mail.gmail.com>"

        def find_sent(self, key, subject):
            return "<msg-123@mail.gmail.com>" if DelayedSentMail.visible_in_sent else None

    monkeypatch.setattr(policy, "live_blockers", lambda *_: [])
    monkeypatch.setattr(submit, "Gmail", DelayedSentMail)
    monkeypatch.setattr(submit, "storage", lambda _s: store)

    # First run: SMTP succeeds, Sent folder does not yet show the message -> SUBMITTED_UNVERIFIED, never resent.
    first = submit.run(conn, live)
    assert first["uncertain"] == 1 and first["confirmed"] == 0
    assert DelayedSentMail.sent_calls == 1
    assert (
        db.scalar(conn, "select state from applications where job_id = %s and not dry_run", (job,))
        == "SUBMITTED_UNVERIFIED"
    )

    # Re-running submit never sends a second email.
    assert submit.run(conn, live)["confirmed"] == 0
    assert DelayedSentMail.sent_calls == 1

    # Once Gmail Sent shows the message, reconcile confirms it cleanly with EMAIL_SENT.
    DelayedSentMail.visible_in_sent = True
    rec = reconcile.run(conn, live, DelayedSentMail())  # type: ignore[arg-type]
    assert rec["found"] == 1
    row = db.one(
        conn,
        "select state, receipt_id, confirmation_source from applications where job_id = %s and not dry_run",
        (job,),
    )
    assert (row["state"], row["receipt_id"], row["confirmation_source"]) == (
        "APPLIED_CONFIRMED",
        "<msg-123@mail.gmail.com>",
        "EMAIL_SENT",
    )


def test_routine_manual_applications_stay_off_todoist_while_critical_tasks_sync(conn, settings):
    demo.collect(conn)
    classify.run(conn)
    tailor.run(conn, settings)
    submit.hand_out(conn, settings)
    api = FakeTasks()
    # Routine APPLY_BY_HAND items have priority 4 -> visible on Dashboard, 0 Todoist noise.
    assert manual.sync(conn, settings, api) == 0
    assert not api.created

    # Critical intervention (e.g. INTERVIEW) has priority 1 -> synced to Todoist.
    manual.add(conn, "reply:m1", "INTERVIEW", "Employer invited you to an interview.", True, priority=1)
    conn.commit()
    assert manual.sync(conn, settings, api) == 1
    assert len(api.created) == 1


def test_email_channel_prioritized_in_cv_queue_and_non_application_emails_ignored(conn, settings):
    from aky_job_engine.pipelines.fulltext import apply_address

    assert apply_address("Please send your CV to bewerbung@demo-epc.de") == "bewerbung@demo-epc.de"
    assert apply_address("Contact inclusiverecruitment@demo.example for inclusive hiring") is None
    assert apply_address("Placeholder defaultuser@test.com in footer") is None

    # Create a higher-scoring MANUAL job first and a lower-scoring API (email) job second.
    manual_job = intake.add(
        conn,
        "Project Controls Manager",
        "Manual Corp",
        "https://manual-corp.example/1",
        "Kadıköy, Istanbul, Türkiye",
        POSTING + " Hybrid office dashboard reporting.",
        "owner",
    )
    email_job = intake.add(
        conn,
        "Contracts Manager",
        "Email EPC",
        "https://email-epc.example/1",
        "Ankara, Türkiye",
        POSTING + " Send your CV to careers@email-epc.example.",
        "owner",
    )
    # Clear manual intake pre-enqueues so tailor.run() enqueues both in its own priority order.
    conn.execute("delete from work_queue")
    conn.commit()
    # With limit=1, the API/email-channel job must be tailored first ahead of the MANUAL job.
    assert tailor.run(conn, settings, limit=1)["cv_built"] == 1
    built = db.scalar(conn, "select job_id from applications order by id limit 1")
    assert built == email_job and built != manual_job


def test_migration_0024_rollback_and_reapply(conn):
    from aky_job_engine.settings import ROOT, Settings

    conn.execute((ROOT / "supabase/rollback/0024_dashboard_salary_display.sql").read_text())
    conn.commit()
    assert not db.scalar(conn, "select to_regprocedure('aky.panel_salary_expectation(text,text)')")
    assert db.scalar(conn, "select has_function_privilege('aky_dashboard', 'aky.panel_job(bigint)', 'execute')")
    assert db.migrate(Settings(database_url=conn.info.dsn)) == ["0024_dashboard_salary_display"]
