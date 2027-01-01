"""Before LIVE: the two worlds, the independent deletion switch, channels from records, repeated failures, readiness."""

from __future__ import annotations

import dataclasses
import json

import pytest
from test_batches import SIM, Machine, jobs, secret  # noqa: F401 - fixtures
from test_channels import LINKEDIN, job_of, platform, reserve

from aky_job_engine import database as db
from aky_job_engine.pipelines import channels, readiness, safeguards_check
from aky_job_engine.security import policy

OWNER = "select owner_write(%s, %s)"


@pytest.fixture
def m(jobs, secret):  # noqa: F811
    return Machine(jobs, secret)


def live(conn):
    conn.execute("update automation_state set bridge_mode = 'LIVE'")
    conn.commit()


def count(conn, sql, *a):
    return db.scalar(conn, sql, a)


def test_the_installed_functions_check_passes_and_leaves_nothing(conn):
    before = count(conn, "select count(*) from audit_log")
    out = safeguards_check.run(conn)
    assert out["failed"] == [], out
    assert count(conn, "select count(*) from job_postings") == 0
    assert count(conn, "select count(*) from audit_log") == before


def test_a_synthetic_test_never_shows_in_the_live_world(m, jobs):  # noqa: F811
    for name in ("linkedin", "indeed"):
        assert platform(m, name, "SESSION_EXPIRED")[0] == 200
    assert not count(jobs, "select platform_open('linkedin')")
    live(jobs)
    assert count(jobs, "select platform_open('linkedin')")
    assert count(jobs, "select string_agg(distinct status, ',') from platform_health") == "HEALTHY"
    assert count(jobs, "select count(*) from platform_health_worlds where status = 'SESSION_EXPIRED' and dry_run") == 2


def test_a_recovery_in_one_world_leaves_the_tasks_of_the_other(m, jobs):  # noqa: F811
    platform(m, "indeed", "SESSION_EXPIRED")
    jobs.execute("select platform_report('indeed', 'SESSION_EXPIRED', 'test', false)")
    jobs.execute("select platform_report('indeed', 'HEALTHY', 'test', true)")
    open_tasks = (
        "select count(*) from manual_actions where reason = 'PLATFORM_SESSION' and resolved_at is null and dry_run = %s"
    )
    assert (count(jobs, open_tasks, True), count(jobs, open_tasks, False)) == (0, 1)


def test_the_owners_off_switch_holds_in_both_worlds(conn):
    conn.execute("select platform_report('indeed', 'DISABLED', 'owner')")
    assert not count(conn, "select platform_open('indeed', true)") and not count(
        conn, "select platform_open('indeed', false)"
    )
    conn.execute("select platform_report('indeed', 'HEALTHY', 'owner')")
    assert count(conn, "select platform_open('indeed', true)") and count(conn, "select platform_open('indeed', false)")


def test_channels_come_from_the_records_and_an_unclear_one_gets_no_address(m, jobs):  # noqa: F811
    job = job_of(jobs)

    def look():
        status, body = m.raw(m.token, "GET", f"/v3/jobs/{job['id']}/channels", {"mode": "DRY_RUN"})
        assert status == 200, body
        return {c["channel_key"]: c for c in body["channels"]}

    def twin(url, name):
        jobs.execute(
            """insert into job_postings (company_id, source_id, external_id, url, apply_url, canonical_hash, title,
                 description_hash, status, duplicate_of)
               select company_id, source_id, %s, %s, %s, %s, title, description_hash, 'DUPLICATE', id from job_postings where id = %s""",
            (name, url, url, name, job["id"]),
        )
        jobs.commit()

    assert "linkedin" not in look()  # nothing is guessed
    twin(LINKEDIN, "li-1")
    assert look()["linkedin"]["url"] == LINKEDIN
    twin("https://www.linkedin.com/jobs/view/4999999999", "li-2")
    seen = look()["linkedin"]
    assert (seen["ambiguous"], seen["url"], seen["blockers"]) == (True, None, ["AMBIGUOUS_TARGET"])
    assert reserve(m, job, LINKEDIN)[0] == 200


@pytest.mark.parametrize("code,kept", [("TimeoutError", True), ("PdfValidationError", False), (None, True)])
def test_three_failures_are_judged_by_their_kind(m, jobs, code, kept):  # noqa: F811
    batch = m.open(1)
    item = batch["items"][0]
    for _ in range(3):
        held = m.take(batch, item)
        more = {"code": code} if code else {}
        assert m.do(item, "release", held, reason="STOPPED_BEFORE_SUBMIT", **more)[0] == 200
        batch = m.open(1) if count(jobs, "select state from batches limit 1") == "OPEN" else batch
    row = jobs.execute("select outcome, code from batch_items where job_id = %s", (item["job_id"],)).fetchone()
    app = jobs.execute(
        "select channel, channel_reason from applications where job_id = %s", (item["job_id"],)
    ).fetchone()
    if kept:
        assert (row["outcome"], row["code"], app["channel"]) == ("SKIPPED", "THREE_ATTEMPTS", "BROWSER")
    else:
        assert (row["outcome"], row["code"]) == ("HANDOFF", "REPEATED_FAILURE")
        assert (app["channel"], app["channel_reason"]) == ("MANUAL", "GATE_REPEATED_FAILURE")
        jobs.execute("update batch_items set finished_at = now() - interval '2 days'")  # no later batch takes it back
        jobs.commit()
        assert item["job_id"] not in [i["job_id"] for i in m.open()["items"]]


def test_a_missing_answer_can_be_given_once_and_is_used(jobs, settings):  # noqa: F811
    channels.sync_answers(jobs)
    assert count(jobs, "select state from answer_keys where key = 'notice_period'") == "ASK_OWNER"
    args = json.dumps({"key": "notice_period", "answer": "invented"})
    assert count(jobs, OWNER, "answer_question", args)["state"] == "SAVED"
    channels.sync_answers(jobs)  # the next engine run keeps it
    assert count(jobs, "select state from answer_keys where key = 'notice_period'") == "APPROVED"
    with pytest.raises(Exception, match="ALREADY_ANSWERED"):
        count(jobs, OWNER, "answer_question", args)
    jobs.rollback()
    assert "invented" not in json.dumps(count(jobs, "select owner_list()"))


def test_nothing_is_ready_for_live_and_each_motor_is_judged_alone(jobs, settings):  # noqa: F811
    real = dataclasses.replace(settings, dry_run=False, submission_enabled=True, outreach_enabled=True, auto_scope=True)
    out = readiness.record(jobs, real)
    assert "NO_APPROVED_SCOPE" in out["api_submission"] and "NO_APPROVED_SCOPE" in out["outreach"]
    assert {"LIVE_DRIVER_MISSING", "NO_PERMITTED_PORTAL", "ANSWERS_MISSING"} <= set(out["browser"])
    assert "LIVE_DRIVER_MISSING" not in out["api_submission"]
    app = {"id": 0, "dry_run": False, "state": "SUBMIT_READY", "role_family": "", "country": "", "company": ""}
    assert "NOT_LIVE_READY" in policy.can_submit(jobs, real, app, "EMAIL").reasons
    assert count(jobs, "select count(*) from live_readiness where not ready") == 4


def test_no_documents_in_live_while_the_browser_is_not_ready(m, jobs):  # noqa: F811
    live(jobs)
    token = count(jobs, "select issue_token('cloud', '{read,claim,pack}', 1)")
    jobs.execute("update api_tokens set mode = 'LIVE' where operator_id = 'cloud'")
    jobs.commit()
    status, body = m.raw(token, "GET", f"/v3/jobs/{job_of(jobs)['id']}/pack", {"mode": "LIVE"})
    assert (status, body["error"]) == (403, "NOT_LIVE_READY")
