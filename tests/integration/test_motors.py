"""Ten motors: own switch, own limit, own records, and one that fails stops no other."""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime

import demo
import pytest

from aky_job_engine import cli
from aky_job_engine import database as db
from aky_job_engine.adapters.storage import storage
from aky_job_engine.pipelines import career_source, career_watch, channels, classify, cleanup, registry, submit, tailor
from aky_job_engine.state import motors
from aky_job_engine.state.transitions import transition


def status(conn, name):
    return next(r for r in motors.status(conn)["motors"] if r["motor"] == name)


def args(**k):
    return argparse.Namespace(**({"command": "process", "name": "", "limit": None, "by": "test"} | k))


@pytest.fixture
def ready(conn, settings):
    demo.collect(conn)
    classify.run(conn)
    tailor.run(conn, settings)
    submit.run(conn, settings)
    return conn


def test_the_code_and_the_database_know_the_same_ten(conn):
    assert [r["motor"] for r in motors.status(conn)["motors"]] == list(motors.MOTORS)
    assert {r["effective"] for r in motors.status(conn)["motors"]} == {"READY"}


def test_requested_and_effective_are_two_things(conn, settings):
    motors.run(conn, settings, "outreach", lambda _: {"skipped": "GMAIL_NOT_CONFIGURED"})
    seen = status(conn, "outreach")
    assert (seen["requested"], seen["effective"], seen["reason"]) == ("ON", "BLOCKED", "GMAIL_NOT_CONFIGURED")
    motors.run(conn, settings, "outreach", lambda _: {"sent": 0})
    assert status(conn, "outreach")["effective"] == "ON"
    motors.switch(conn, "outreach", "OFF", None, "test")
    assert (status(conn, "outreach")["effective"], status(conn, "inbox")["effective"]) == ("OFF", "READY")


def test_off_means_that_no_work_is_done(conn, settings):
    motors.switch(conn, "cv", "OFF", None, "test")
    assert motors.run(conn, settings, "cv", lambda _: pytest.fail("ran")) == {"skipped": "SWITCHED_OFF"}
    assert db.scalar(conn, "select outcome from motor_runs") == "SKIPPED"


def test_the_global_stop_beats_every_switch_but_the_audit_goes_on(conn, settings):
    conn.execute("update automation_state set global_state = 'STOPPED'")
    assert motors.run(conn, settings, "inbox", lambda _: pytest.fail("ran")) == {"skipped": "GLOBAL_STOP"}
    assert motors.run(conn, settings, "audit", lambda _: {"problems": []}) == {"problems": []}
    assert (status(conn, "inbox")["effective"], status(conn, "audit")["effective"]) == ("STOPPED", "ON")


def test_one_failing_motor_stops_no_other_and_the_run_is_red(conn, settings, monkeypatch, capsys):
    demo.collect(conn)
    monkeypatch.setattr(cleanup, "run", lambda *_a: (_ for _ in ()).throw(ValueError("private detail")))
    monkeypatch.setattr(classify, "run", lambda *_a: (_ for _ in ()).throw(RuntimeError("SCORING_BROKEN")))
    with pytest.raises(RuntimeError, match="MOTOR_FAILED"):
        cli._process(conn, settings, args())
    assert (status(conn, "scoring")["effective"], status(conn, "cleanup")["effective"]) == ("FAILING", "FAILING")
    assert status(conn, "cv")["effective"] == "ON" and status(conn, "api_submission")["effective"] == "ON"
    assert "private detail" not in capsys.readouterr().out
    assert "private detail" not in db.scalar(conn, "select string_agg(r::text, ' ') from motor_runs r")


def test_a_whole_process_run_writes_one_record_per_motor(conn, settings):
    demo.collect(conn)
    out = cli._process(conn, settings, args())
    assert out["cv"]["cv_built"] == 4 and out["hand_out"]["manual_only"] == 4 and out["cleanup"]["mode"] == "COUNT_ONLY"
    rows = conn.execute("select motor, outcome from motor_runs order by id").fetchall()
    assert [(r["motor"], r["outcome"]) for r in rows] == [
        (m, "OK") for m in ("scoring", "cv", "api_submission", "cleanup")
    ]


def test_limits(conn, settings):
    motors.switch(conn, "cv", None, 1, "test")
    demo.collect(conn)
    assert cli._process(conn, settings, args())["cv"]["cv_built"] == 1
    motors.switch(conn, "cv", None, 0, "test")
    assert status(conn, "cv")["limit"] == motors.MOTORS["cv"].default
    for name, limit, code in (
        ("cv", 51, "LIMIT_TOO_HIGH"),
        ("audit", 5, "MOTOR_HAS_NO_LIMIT"),
        ("dashboard", 1, "UNKNOWN"),
    ):
        with pytest.raises(ValueError, match=code):
            motors.switch(conn, name, None, limit, "test")


def test_one_motor_alone(conn, settings):
    demo.collect(conn)
    assert cli._motor(conn, settings, args(action="run", name="scoring"))["scoring"]["score"]["SHORTLISTED"] == 4
    assert db.scalar(conn, "select count(*) from cv_variants") == 0
    with pytest.raises(ValueError, match="ANTIGRAVITY"):
        cli._motor(conn, settings, args(action="run", name="browser"))
    assert cli._motor(conn, settings, args(action="off", name="cv"))["motor"]["effective"] == "OFF"
    json.dumps(cli._motor(conn, settings, args(action="status")))


def test_a_lost_run_is_seen(conn):
    conn.execute("insert into motor_runs (motor, dry_run, run_ref, started_at) values ('cv', true, 'x', now() - interval '4 hours')")  # fmt: skip
    assert (status(conn, "cv")["effective"], status(conn, "cv")["reason"]) == ("FAILING", "RUN_LOST")


# --- channels ---


@pytest.mark.parametrize(
    ("change", "want"),
    [
        ({"description": "Please send your CV to jobs@demo-epc.example to apply."}, ("API", "ADDRESS_NAMED_IN_POSTING")),
        ({"description": "Please send your CV to jobs@demo-epc.example to apply.", "refused": True}, ("MANUAL", "PORTAL_NOT_CHECKED")),
        ({"apply_url": "https://www.linkedin.com/jobs/view/1"}, ("MANUAL", "PLATFORM_FORBIDS_AUTOMATION")),
        ({"provider": "greenhouse"}, ("MANUAL", "BOT_CHECK_ON_FORM")),
        ({}, ("MANUAL", "PORTAL_NOT_CHECKED")),
        ({"apply_url": "https://careers.demo.example/jobs/4"}, ("BROWSER", "PORTAL_CHECKED")),
        ({"apply_url": None}, ("MANUAL", "PORTAL_NOT_CHECKED")),
    ],
)  # fmt: skip
def test_channels(monkeypatch, change, want):
    entry = {"checked": "2026-12-31", "terms_url": "https://careers.demo.example/terms", "automation": "ALLOWED", "bot_check": "NONE"}  # fmt: skip
    monkeypatch.setattr(channels, "config", lambda _: {"browser_portals": {"careers.demo.example": entry}})
    app = {"description": "A job.", "refused": False, "provider": "custom", "apply_url": "https://x.example/1"} | change
    assert channels.classify(app) == want


@pytest.mark.parametrize("change", [{"terms_url": ""}, {"bot_check": "RECAPTCHA"}, {"automation": "UNKNOWN"}, {"checked": None}])  # fmt: skip
def test_a_portal_without_proof_is_refused(monkeypatch, change):
    entry = {"checked": "2026-12-31", "terms_url": "https://a.example/t", "automation": "ALLOWED", "bot_check": "NONE"}
    monkeypatch.setattr(channels, "config", lambda _: {"browser_portals": {"a.example": entry | change}})
    with pytest.raises(RuntimeError, match="PORTAL_ENTRY_NOT_PROVEN"):
        channels.portals()


def test_no_portal_is_permitted_today():
    assert channels.portals() == {}


# --- cleanup ---


def files(settings):
    return sorted(p for p in (settings.var_dir / "storage" / "jobs").rglob("*") if p.is_file())


def test_cleanup_counts_and_deletes_only_when_asked(ready, settings, monkeypatch):
    conn, store = ready, storage(settings)
    before = files(settings)
    assert before and cleanup.run(conn, store)["packs"] == 0
    conn.execute("update cv_variants set created_at = now() - interval '40 days'")
    assert cleanup.run(conn, store)["packs"] == 0  # every one still waits for its application
    a, b = (r["id"] for r in conn.execute("select id from applications order by id limit 2").fetchall())
    transition(conn, "applications", a, "SUBMITTED_UNVERIFIED", submitted_at=datetime.now(UTC))
    transition(conn, "applications", a, "APPLIED_CONFIRMED", receipt_id="SIM-1", confirmation_source="SIMULATED")
    transition(conn, "applications", b, "SUBMITTED_UNVERIFIED", submitted_at=datetime.now(UTC))
    conn.execute("update applications set updated_at = now() - interval '40 days'")
    assert cleanup.run(conn, store)["packs"] == 0  # the owner has not got the documents yet
    db.audit(conn, "applications", a, "DIGEST_SENT")
    seen = cleanup.run(conn, store)
    assert (seen["packs"], seen["deleted_files"], seen["mode"]) == (1, 0, "COUNT_ONLY") and files(settings) == before
    monkeypatch.setenv("CV_CLEANUP_DELETE", "true")
    done = cleanup.run(conn, store)
    assert done["deleted_files"] == done["files"] == len(before) - len(files(settings)) > 0
    assert cleanup.run(conn, store)["packs"] == 0
    kept = db.one(
        conn, "select v.* from cv_variants v join applications a on a.cv_variant_id = v.id where a.id = %s", (a,)
    )
    assert kept["files_deleted_at"] and kept["content_hash"]  # the record of what was sent stays


def test_cleanup_touches_only_job_folders(ready, settings, monkeypatch):
    monkeypatch.setenv("CV_CLEANUP_DELETE", "true")
    ready.execute(
        "update cv_variants set created_at = now() - interval '40 days', storage_keys = '{\"cv_pdf\": \"profile/master.pdf\"}'"
    )
    ready.execute("update applications set state = 'CLOSED', updated_at = now() - interval '40 days'")
    with pytest.raises(RuntimeError, match="UNEXPECTED_FILE_PLACE"):
        cleanup.run(ready, storage(settings))


# --- career pages ---


def test_career_pages_are_looked_at_once_a_week(conn, monkeypatch):
    registry.load(conn)
    seen = career_source.Source("OK", careers_url="https://a.example/careers", systems={"greenhouse": "new-board"})
    monkeypatch.setattr(career_source, "read", lambda *_a: seen)
    total = db.scalar(conn, "select count(*) from company_registry")
    first = career_watch.run(conn, 1000, client=object())
    assert first["looked"] == total and first["changed"] == 0
    assert career_watch.run(conn, 1000, client=object())["looked"] == 0
    found = db.scalar(conn, "select count(*) from audit_log where event_code = 'BOARD_FOUND'")
    assert found == first["new_boards"] == first["ok"]
    conn.execute("update career_checks set checked_at = now() - interval '8 days'")
    seen.systems = {"greenhouse": "other-board"}
    assert career_watch.run(conn, 1000, client=object())["changed"] == first["ok"]
    conn.execute("update career_checks set checked_at = now() - interval '8 days'")
    monkeypatch.setattr(career_source, "read", lambda *_a: 1 / 0)
    assert career_watch.run(conn, 2, client=object())["error"] == 2
