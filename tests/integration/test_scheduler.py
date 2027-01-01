"""Slots, retries and the canary. `net` and `vault` are stand-ins: they exist only on Supabase."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

import pytest
import yaml

from aky_job_engine import cli
from aky_job_engine import database as db
from aky_job_engine.settings import ROOT

T0 = datetime(2026, 12, 30, 8, 18, tzinfo=UTC)  # a Wednesday, one minute after the discover slot
STUBS = """
create schema net; create schema vault;
create table net._http_response (id bigint, status_code int, content text, timed_out boolean, error_msg text);
create table net.calls (id bigint generated always as identity, url text, body jsonb, headers jsonb);
create table vault.decrypted_secrets (name text, decrypted_secret text);
create function net.http_post(url text, body jsonb, headers jsonb, timeout_milliseconds int) returns bigint language sql as
  'insert into net.calls (url, body, headers) values (url, body, headers) returning id';
insert into vault.decrypted_secrets values ('aky_github_dispatch', 'tok');
update aky.automation_state set scheduler_enabled = true, scheduler_repository = 'o/r';
"""


@pytest.fixture
def sched(conn):
    conn.execute(STUBS)
    conn.commit()
    return conn


def tick(conn, at=T0):
    out = db.scalar(conn, "select scheduler_tick(%s)", (at,))
    conn.commit()
    return out


def slot(conn, workflow="discover"):
    return db.one(conn, "select * from schedule_slots where workflow = %s order by slot desc limit 1", (workflow,))


def answer(conn, status, content="", **k):
    row = slot(conn)
    conn.execute("delete from net._http_response")
    conn.execute("insert into net._http_response values (%s,%s,%s,%s,%s)",
                 (row["request_id"], status, content, k.get("timed_out", False), k.get("error")))  # fmt: skip


def calls(conn):
    return conn.execute("select * from net.calls order by id").fetchall()


def test_native_and_supabase_schedules_name_the_same_slots(conn):
    """The cron lines of the workflows and the table must never drift apart."""
    for r in conn.execute("select * from schedule_config").fetchall():
        flow = yaml.safe_load((ROOT / f".github/workflows/{r['workflow']}.yml").read_text(encoding="utf-8"))
        minute, hours, _, _, days = flow[True]["schedule"][0]["cron"].split()
        assert (int(minute), [int(h) for h in hours.split(",")]) == (r["minute"], r["hours"]), r["workflow"]
        a, _, b = days.replace("*", "0-6").partition("-")
        assert list(range(int(a), int(b or a) + 1)) == r["days"], r["workflow"]
        assert "slot" in flow[True]["workflow_dispatch"]["inputs"]
        assert next(iter(flow["jobs"].values()))["env"]["AKY_SLOT"] == "${{ inputs.slot }}"


def test_one_slot_one_request(sched):
    assert tick(sched)["dispatched"] == 1
    assert tick(sched)["dispatched"] == 0 == tick(sched, T0 + timedelta(minutes=5))["dispatched"]
    (c,) = calls(sched)
    assert c["url"].endswith("/repos/o/r/actions/workflows/discover.yml/dispatches")
    # not forced: the central settings and the owner's approval decide (0023)
    assert c["body"]["inputs"] == {"dry_run": "false", "slot": "2026-12-30T08:17Z"}
    assert db.scalar(sched, "select count(*) from audit_log where safe_metadata::text like %s", ("%tok%",)) == 0


def test_accepted_is_not_finished_and_a_missing_run_is_tried_again(sched):
    tick(sched)
    answer(sched, 204)
    tick(sched, T0 + timedelta(minutes=5))
    assert slot(sched)["state"] == "DISPATCHED"
    at = T0
    for _ in range(4):
        at += timedelta(minutes=41)
        tick(sched, at)
        at += timedelta(minutes=41)
        tick(sched, at)
    row = db.one(sched, "select * from schedule_slots where workflow = 'discover' and slot = '2026-12-30 08:17Z'")
    assert (row["state"], row["last_error"]) == ("FAILED", "ACCEPTED_BUT_NO_RUN") and row["attempts"] <= 3


def test_run_id_is_kept_and_only_the_run_finishes_the_slot(sched):
    tick(sched)
    answer(sched, 200, '{"workflow_run_id": 991, "html_url": "x"}')
    tick(sched, T0 + timedelta(minutes=5))
    row = slot(sched)
    assert (row["state"], row["github_run_id"]) == ("DISPATCHED", "991")
    assert db.scalar(sched, "select slot_start('discover', %s, '991', 'SUPABASE')", (row["slot"],))
    assert not db.scalar(sched, "select slot_start('discover', %s, '992', 'GITHUB')", (row["slot"],))
    sched.execute("select slot_finish('discover', %s, '992', null)", (row["slot"],))
    assert slot(sched)["state"] == "RUNNING"
    sched.execute("select slot_finish('discover', %s, '991', null)", (row["slot"],))
    assert slot(sched)["state"] == "DONE"
    assert not db.scalar(sched, "select slot_start('discover', %s, '993', 'GITHUB')", (row["slot"],))


@pytest.mark.parametrize(("status", "state"), [(401, "FAILED"), (404, "FAILED"), (429, "RETRY"), (500, "RETRY")])
def test_refusals(sched, status, state):
    tick(sched)
    answer(sched, status)
    tick(sched, T0 + timedelta(minutes=5))
    assert (slot(sched)["state"], slot(sched)["last_error"]) == (state, f"GITHUB_{status}")


def test_other_workflows_wait_for_two_finished_canary_slots(sched):
    at = datetime(2026, 12, 30, 9, 24, tzinfo=UTC)  # one minute after the process slot
    tick(sched, at)
    assert db.scalar(sched, "select count(*) from schedule_slots where workflow = 'process'") == 0
    for day in (28, 29):
        sched.execute("insert into schedule_slots (workflow, slot, origin, state) values ('discover', %s, 'SUPABASE', 'DONE')",
                      (datetime(2026, 12, day, 8, 17, tzinfo=UTC),))  # fmt: skip
    tick(sched, at)
    assert db.scalar(sched, "select count(*) from schedule_slots where workflow = 'process'") == 1


def test_stop_switch_off_and_missing_token(sched):
    sched.execute("update automation_state set global_state = 'STOPPED'")
    assert tick(sched) == {"skipped": "STOPPED"}
    sched.execute("update automation_state set global_state = 'RUNNING', scheduler_enabled = false")
    assert tick(sched) == {"skipped": "DISABLED"}
    sched.execute("update automation_state set scheduler_enabled = true")
    sched.execute("delete from vault.decrypted_secrets")
    assert tick(sched)["dispatched"] == 0 and slot(sched)["last_error"] == "TOKEN_MISSING"
    assert not calls(sched)


def test_a_second_run_for_the_same_slot_ends_without_work(settings, monkeypatch, capsys, conn):
    monkeypatch.setenv("DATABASE_URL", settings.database_url)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "schedule")
    for run, skipped in (("1", False), ("2", True)):
        monkeypatch.setenv("GITHUB_RUN_ID", run)
        cli.main(["inbox"])
        assert ("SLOT_TAKEN" in capsys.readouterr().out) is skipped
    row = slot(conn, "inbox")
    assert (row["state"], row["origin"], row["github_run_id"]) == ("DONE", "GITHUB", "1")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")  # by hand: always works
    cli.main(["inbox"])
    assert "SLOT_TAKEN" not in capsys.readouterr().out


def test_the_owner_can_look_and_switch_off(settings, monkeypatch, capsys, sched):
    monkeypatch.setenv("DATABASE_URL", settings.database_url)
    tick(sched)
    assert cli.main(["scheduler", "status"]) == 0
    out = capsys.readouterr().out
    assert '"scheduler_enabled": true' in out and '"discover"' in out and "tok" not in out
    assert cli.main(["scheduler", "off"]) == 0
    assert tick(sched) == {"skipped": "DISABLED"}


def test_a_repaired_token_gets_the_refused_slot_another_try(sched):
    now = datetime.now(UTC)
    for hours, error in ((1, "GITHUB_404"), (2, "TOO_LATE"), (5, "GITHUB_404")):
        sched.execute("insert into schedule_slots (workflow, slot, origin, state, attempts, last_error, finished_at) "
                      "values ('discover', %s, 'SUPABASE', 'FAILED', 1, %s, now())", (now - timedelta(hours=hours), error))  # fmt: skip
    cli.retry_refused(sched)
    states = [r["state"] for r in sched.execute("select state from schedule_slots order by slot desc").fetchall()]
    assert states == ["RETRY", "FAILED", "FAILED"]


def test_no_secret_and_no_live_run_in_the_scheduler_sql():
    text = (ROOT / "supabase/migrations/0009_scheduler.sql").read_text(encoding="utf-8")
    assert not re.search(r"github_pat_|ghp_", text) and "'dry_run', 'true'" in text


def test_a_requested_run_starts_without_a_slot_and_blocks_nothing(sched):
    """0025 wrote a made-up slot: the run failed with NOT_A_SLOT and held back every other dispatch."""
    sched.execute("select request_run('outreach')")
    sched.commit()
    (c,) = calls(sched)
    assert c["url"].endswith("/actions/workflows/outreach.yml/dispatches")
    assert c["body"] == {"ref": "main", "inputs": {"dry_run": "false"}}
    assert db.scalar(sched, "select count(*) from schedule_slots") == 0
    assert tick(sched)["dispatched"] == 1


def test_the_rows_of_the_fault_are_removed_and_real_slots_stay(sched):
    sched.execute("""insert into schedule_slots (workflow, slot, origin, state) values
        ('outreach', date_trunc('minute', now()) + interval '1 second' * 0, 'SUPABASE', 'DISPATCHED'),
        ('outreach', latest_slot('outreach'), 'SUPABASE', 'FAILED')""")
    sql = (ROOT / "supabase/migrations/0027_request_run_without_slot.sql").read_text(encoding="utf-8")
    sched.execute("update schema_migrations set applied_at = now() - interval '30 days' where version like '0025%'")
    sched.execute(sql)
    sched.commit()
    left = sched.execute("select state from schedule_slots").fetchall()
    assert [r["state"] for r in left] == ["FAILED"]
    assert len(calls(sched)) == 2
