"""Central operating settings: code defaults, the owner's changes, and no LIVE run without the owner's approval."""

import dataclasses
import json

import demo
import psycopg
import pytest

from aky_job_engine.adapters.storage import storage
from aky_job_engine.pipelines import classify, operations, tailor
from aky_job_engine.security.policy import can_submit

REFUSED = psycopg.errors.RaiseException
NAMES = ("DRY_RUN", "SEARCH_AREAS", "MAX_APPLICATIONS_PER_DAY", "APPLY_DIGEST_ENABLED", "OWNER_EMAIL_NOTIFICATIONS_ENABLED")  # fmt: skip


@pytest.fixture(autouse=True)
def restore_env(monkeypatch):
    for name in NAMES:
        monkeypatch.setenv(name, "")


def operate(conn, action, **args):
    return conn.execute("select owner_operate(%s, %s) as r", (action, json.dumps(args))).fetchone()["r"]


def approve(conn):
    return operate(conn, "go_live", statement="I APPROVE LIVE SENDING")


def test_defaults_without_approval_stay_a_simulation(conn, settings):
    s = operations.apply(conn, dataclasses.replace(settings, dry_run=False))
    assert s.dry_run and s.auto_scope
    assert not s.submission_enabled  # assisted mode: the owner applies, nothing is submitted on its own
    assert not (s.outreach_enabled or s.cv_delete or s.cv_archive_email)
    assert operations.status(conn)["search_areas"] == ["ISTANBUL", "TR", "EU", "UK", "ME"]
    assert operations.status(conn)["daily_limit"] == 1


def test_one_approval_opens_live_and_dry_run_takes_it_back(conn, settings, monkeypatch):
    with pytest.raises(REFUSED, match="APPROVAL_STATEMENT_REQUIRED"):
        operate(conn, "go_live")
    conn.rollback()
    assert approve(conn) == {"state": "LIVE_APPROVED"}
    conn.commit()
    assert not operations.apply(conn, settings).dry_run
    scope = conn.execute("select countries, max_per_day from approved_scope where revoked_at is null").fetchone()
    assert sorted(scope["countries"]) == ["EU", "ME", "TR", "UK"] and scope["max_per_day"] == 10
    monkeypatch.setenv("DRY_RUN", "true")  # a run forced to simulate stays one
    assert operations.apply(conn, settings).dry_run
    monkeypatch.setenv("DRY_RUN", "")
    operate(conn, "setting", key="mode", value="DRY_RUN")
    conn.commit()
    assert operations.apply(conn, settings).dry_run
    assert not conn.execute("select 1 from approved_scope where revoked_at is null").fetchone()


def test_live_cannot_be_set_as_a_plain_setting_and_values_are_checked(conn):
    for key, value, code in (
        ("mode", "LIVE", "LIVE_NEEDS_APPROVAL"),
        ("daily_limit", "11", "BAD_VALUE"),
        ("search_areas", "MARS", "BAD_AREA"),
        ("outreach", "true", "UNKNOWN_SETTING"),
    ):
        with pytest.raises(REFUSED, match=code):
            operate(conn, "setting", key=key, value=value)
        conn.rollback()
    operate(conn, "setting", key="search_areas", value="istanbul, uk")
    operate(conn, "setting", key="daily_limit", value="5")
    conn.commit()
    assert operations.status(conn)["search_areas"] == ["ISTANBUL", "UK"]
    assert operations.status(conn)["daily_limit"] == 1  # the pilot stage is lower than the owner's bound


def test_emergency_stop_and_motor_switch(conn, settings):
    approve(conn)
    operate(conn, "stop")
    conn.commit()
    assert operations.apply(conn, settings).dry_run and operations.status(conn)["stopped"]
    with pytest.raises(REFUSED, match="STOPPED_RESUME_FIRST"):
        approve(conn)
    conn.rollback()
    operate(conn, "resume")
    operate(conn, "motor", motor="browser", value="OFF")
    conn.commit()
    assert operations.apply(conn, settings).dry_run  # resuming does not bring the approval back
    assert conn.execute("select requested from motors where name = 'browser'").fetchone()["requested"] == "OFF"


def test_a_real_application_needs_a_posting_that_is_still_open(conn, settings):
    demo.collect(conn)
    classify.run(conn)
    live = dataclasses.replace(settings, dry_run=False, candidate_email="p@example.invalid", candidate_phone="+90 000")
    tailor.run(conn, live, store=storage(settings))
    app = conn.execute(
        """select a.*, s.role_family, s.dimensions->>'country' as country, c.legal_name as company from applications a
           join companies c on c.id = a.company_id
           join lateral (select * from job_scores where job_id = a.job_id order by evaluated_at desc, id desc limit 1) s on true
           where not a.dry_run order by a.id limit 1"""
    ).fetchone()
    app["state"] = "SUBMIT_READY"
    assert "POSTING_CLOSED" not in can_submit(conn, live, app, "EMAIL").reasons
    conn.execute("update job_postings set status = 'CLOSED' where id = %s", (app["job_id"],))
    assert "POSTING_CLOSED" in can_submit(conn, live, app, "EMAIL").reasons
