"""Batches: what survives the end of a machine, what a replaced machine may no longer do, what goes to a person."""

from __future__ import annotations

import json
import uuid

import demo
import psycopg
import pytest

from aky_job_engine import database as db
from aky_job_engine.pipelines import channels, classify, submit, tailor
from aky_job_engine.settings import ROOT

ASK = {"mode": "DRY_RUN", "schema_version": "3.0"}
NOW = "2026-12-31T07:00:00Z"
SIM = {"id": "SIM-1", "kind": "SIMULATED"}


class Machine:
    """One start of the operator: a session of its own under the same lasting identity."""

    def __init__(self, conn, secret):
        self.conn = conn
        self.token = self.raw(secret, "POST", "/v3/token", ASK | {"operator_id": "cloud"})[1]["access_token"]

    def raw(self, token, method, path, body, key=None):
        query, body = (body, {}) if method == "GET" else ({}, body)
        out = db.scalar(self.conn, "select bridge(%s,%s,%s,%s,%s,%s)", (token, method, path, json.dumps(query), json.dumps(body), key))  # fmt: skip
        self.conn.commit()
        return out["status"], out["body"]

    def post(self, path, key=None, **body):
        return self.raw(self.token, "POST", path, ASK | body, key or uuid.uuid4().hex)

    def open(self, n=10):
        status, batch = self.post("/v3/batches", operator_id="cloud", max_jobs=n)
        assert status == 200, batch
        return batch

    def claim(self, batch, item):
        return self.post(f"/v3/jobs/{item['job_id']}/claim", expected_revision=item["revision"], operator_id="cloud", batch_id=batch["batch_id"])  # fmt: skip

    def take(self, batch, item, pack=True):
        status, lease = self.claim(batch, item)
        assert status == 200, lease
        held = {"lease_id": lease["lease_id"], "fencing_token": lease["fencing_token"]}
        if pack:
            q = {"mode": "DRY_RUN", "expected_revision": item["revision"]} | held
            assert self.raw(self.token, "GET", f"/v3/jobs/{item['job_id']}/pack", q)[0] == 200
        return held

    def do(self, item, step, held, **k):
        return self.post(f"/v3/jobs/{item['job_id']}/{step}", **held, **k)

    def confirm(self, item, held):
        assert self.do(item, "submitting", held)[0] == 200
        return self.do(item, "result", held, expected_revision=item["revision"], outcome="APPLIED_CONFIRMED", observed_at=NOW, receipt=SIM)  # fmt: skip


@pytest.fixture
def jobs(conn, settings):
    """Four jobs with their documents, on a portal that counts as permitted."""
    demo.collect(conn)
    classify.run(conn)
    tailor.run(conn, settings)
    submit.run(conn, settings)
    channels.sync_answers(conn)
    conn.execute("update applications set channel = 'BROWSER'")
    conn.commit()
    return conn


@pytest.fixture
def secret(jobs):
    out = db.scalar(jobs, "select create_service('cloud')")
    jobs.commit()
    return out


def outcomes(conn):
    rows = conn.execute("select outcome, count(*) as n from batch_items group by 1").fetchall()
    return {r["outcome"]: r["n"] for r in rows}


def browser(conn):
    return next(r for r in conn.execute("select * from motor_status()") if r["motor"] == "browser")


def test_a_batch_from_start_to_end(jobs, secret):
    m = Machine(jobs, secret)
    batch = m.open()
    assert len(batch["items"]) == 4 and batch["resumed"] == 0 and batch["state"] == "OPEN"
    assert browser(jobs)["effective"] == "RUNNING"
    for item in batch["items"]:
        assert m.confirm(item, m.take(batch, item))[0] == 200
    assert db.scalar(jobs, "select state from batches") == "DONE"
    seen = browser(jobs)
    assert (seen["effective"], seen["last_counts"]) == (
        "ON",
        {"simulated": {"applied_confirmed": 4}, "real_applications": 0},
    )
    count = {r["world"]: r["confirmed"] for r in jobs.execute("select * from application_counters")}
    assert count == {"REAL": 0, "SIMULATED": 4}
    assert m.open()["items"] == []


def test_only_permitted_portals_get_into_a_batch(jobs, secret):
    jobs.execute("update applications set channel = 'MANUAL', channel_reason = 'BOT_CHECK_ON_FORM'")
    jobs.commit()
    batch = Machine(jobs, secret).open()
    assert batch["items"] == [] and batch["state"] == "DONE" and batch["by_hand"] == {"BOT_CHECK_ON_FORM": 4}
    assert (browser(jobs)["effective"], browser(jobs)["reason"]) == ("BLOCKED", "NO_JOB_ON_A_PERMITTED_PORTAL")


def test_the_list_carries_no_personal_data_and_no_answer(jobs, secret):
    batch = Machine(jobs, secret).open()
    assert set(batch["items"][0]) == {"job_id", "revision", "url", "attempts", "outcome", "code", "busy",
        "channel_key", "channel", "target_channel", "owner_answers"}  # fmt: skip
    assert set(batch["answers"].values()) == {"APPROVED", "ASK_OWNER"}
    bank = json.loads((ROOT / "examples/profile/approved_answer_bank.json").read_text(encoding="utf-8"))
    stored = db.scalar(jobs, "select string_agg(k::text, ' ') from answer_keys k")
    assert not [v for v in bank.values() if isinstance(v, str) and len(v) > 8 and v in stored]


def test_a_new_machine_goes_on_and_the_old_one_is_out(jobs, secret):
    old = Machine(jobs, secret)
    batch = old.open()
    done, begun, pressed, fresh = batch["items"]
    old.confirm(done, old.take(batch, done))
    held = old.take(batch, begun)  # documents taken, nothing pressed
    sent = old.take(batch, pressed)
    assert old.do(pressed, "submitting", sent)[0] == 200  # and then the quota ended it

    new = Machine(jobs, secret)
    again = new.open()
    assert again["batch_id"] == batch["batch_id"] and again["resumed"] == 1
    left = {i["job_id"]: (i["outcome"], i["busy"]) for i in again["items"]}
    assert left[done["job_id"]] == ("APPLIED_CONFIRMED", False)
    assert left[begun["job_id"]] == (None, False) and left[fresh["job_id"]] == (None, False)
    assert left[pressed["job_id"]] == (None, True)  # nobody may take it while its answer is open

    assert old.do(begun, "submitting", held)[1]["error"] == "LEASE_LOST"
    assert old.claim(batch, fresh)[1]["error"] == "BATCH_NOT_YOURS"
    assert new.claim(again, pressed)[1]["error"] == "LEASE_HELD"
    assert new.confirm(begun, new.take(again, begun))[0] == 200

    # The pressed one is never offered again: after its lease a person has to look.
    jobs.execute(
        "update job_leases set acquired_at = now() - interval '1 hour', expires_at = now() - interval '1 minute' where state = 'ACTIVE'"
    )
    jobs.commit()
    third = Machine(jobs, secret).open()
    assert {i["job_id"]: i["outcome"] for i in third["items"]}[pressed["job_id"]] == "UNCERTAIN"
    assert db.scalar(jobs, "select count(*) from manual_actions where reason = 'CHECK_RECEIPT' and resolved_at is null") == 1  # fmt: skip


def test_a_lease_that_ran_out_before_the_button_is_free_again(jobs, secret):
    m = Machine(jobs, secret)
    batch = m.open()
    item = batch["items"][0]
    m.take(batch, item)
    jobs.execute(
        "update job_leases set acquired_at = now() - interval '1 hour', expires_at = now() - interval '1 minute'"
    )
    jobs.commit()
    assert m.claim(batch, item)[0] == 200
    assert db.scalar(jobs, "select count(*) from manual_actions where reason = 'CHECK_RECEIPT'") == 0


def test_the_button_has_to_be_announced(jobs, secret):
    m = Machine(jobs, secret)
    batch = m.open()
    a, b, *_ = batch["items"]
    held = m.take(batch, a, pack=False)
    assert m.do(a, "submitting", held)[1]["error"] == "PACK_NOT_TAKEN"
    held = {**held}
    q = {"mode": "DRY_RUN", "expected_revision": a["revision"]} | held
    assert m.raw(m.token, "GET", f"/v3/jobs/{a['job_id']}/pack", q)[0] == 200
    early = m.do(a, "result", held, expected_revision=a["revision"], outcome="APPLIED_CONFIRMED", observed_at=NOW, receipt=SIM)  # fmt: skip
    assert early == (409, {"error": "SUBMITTING_NOT_ANNOUNCED"})
    assert m.do(a, "submitting", held)[0] == 200
    assert m.do(a, "release", held, reason="NOT_STARTED")[1]["error"] == "ONLY_UNCERTAIN_AFTER_SUBMITTING"
    assert m.do(a, "handoff", held, code="CAPTCHA")[1]["error"] == "ALREADY_SUBMITTING"
    assert m.do(a, "release", held, reason="UNCERTAIN")[0] == 200
    assert m.claim(batch, a)[0] == 409
    # the stop switch is asked again right before the button
    held = m.take(batch, b)
    jobs.execute("update automation_state set global_state = 'STOPPED'")
    jobs.commit()
    assert m.do(b, "submitting", held) == (403, {"error": "STOPPED"})


def test_a_question_without_an_answer_waits_for_the_owner_and_comes_back(jobs, secret, monkeypatch):
    m = Machine(jobs, secret)
    batch = m.open()
    item = batch["items"][0]
    held = m.take(batch, item)
    ask = [{"question": "What is your salary expectation?", "key": "salary_expectation"}]
    assert m.do(item, "handoff", held, code="UNKNOWN_QUESTION")[1]["error"] == "QUESTIONS_1_TO_20"
    assert m.do(item, "handoff", held, code="UNKNOWN_QUESTION", questions=ask)[1]["status"] == "HANDOFF"
    assert db.scalar(jobs, "select status from bridge_jobs(true) where job_id = %s", (item["job_id"],)) != "READY_TO_APPLY"  # fmt: skip
    assert channels.sync_answers(jobs)["jobs_back"] == 0
    bank = channels.data("approved_answer_bank") | {"salary_expectation": "an approved answer"}
    monkeypatch.setattr(channels, "data", lambda _: bank)
    assert channels.sync_answers(jobs)["jobs_back"] == 1
    assert db.scalar(jobs, "select status from bridge_jobs(true) where job_id = %s", (item["job_id"],)) == "READY_TO_APPLY"  # fmt: skip
    assert "an approved answer" not in db.scalar(jobs, "select string_agg(k::text, ' ') from answer_keys k")


def test_a_wall_makes_the_job_manual_for_good(jobs, secret):
    m = Machine(jobs, secret)
    batch = m.open()
    a, b, *_ = batch["items"]
    assert m.do(a, "handoff", m.take(batch, a), code="NICE_WEATHER")[1]["error"] == "BAD_CODE"
    jobs.execute("update job_leases set state = 'RELEASED', closed_at = now() where state = 'ACTIVE'")
    assert m.do(a, "handoff", m.take(batch, a), code="CAPTCHA")[0] == 200
    channels.run(jobs, True)
    row = db.one(jobs, "select channel, channel_reason from applications where job_id = %s", (a["job_id"],))
    assert row == {"channel": "MANUAL", "channel_reason": "GATE_CAPTCHA"}
    # the portal already knows this application: nobody applies again before a person has looked
    assert m.do(b, "handoff", m.take(batch, b), code="ALREADY_APPLIED")[0] == 200
    assert m.claim(batch, b)[0] == 409
    assert outcomes(jobs)["HANDOFF"] == 2


def test_three_attempts_and_no_more(jobs, secret):
    m = Machine(jobs, secret)
    batch = m.open(1)
    item = batch["items"][0]
    for _ in range(3):
        held = m.take(batch, item, pack=False)
        assert m.do(item, "release", held, reason="STOPPED_BEFORE_SUBMIT")[0] == 200
    assert db.scalar(jobs, "select code from batch_items") == "THREE_ATTEMPTS"
    assert item["job_id"] not in [i["job_id"] for i in m.open()["items"]]  # not again on the same day


def test_the_browser_motor_has_its_own_switch(jobs, secret):
    m = Machine(jobs, secret)
    batch = m.open()
    held = m.take(batch, batch["items"][0])
    jobs.execute("update motors set requested = 'OFF' where name = 'browser'")
    jobs.commit()
    assert m.post("/v3/batches", operator_id="cloud", max_jobs=5) == (403, {"error": "MOTOR_OFF"})
    assert m.claim(batch, batch["items"][1]) == (403, {"error": "MOTOR_OFF"})
    assert m.do(batch["items"][0], "submitting", held) == (403, {"error": "MOTOR_OFF"})
    assert m.do(batch["items"][0], "release", held, reason="STOPPED_BEFORE_SUBMIT")[0] == 200  # going back is allowed
    assert browser(jobs)["effective"] == "OFF"


def test_the_owners_limit_beats_the_wish_of_the_machine(jobs, secret):
    jobs.execute("update motors set max_per_run = 2 where name = 'browser'")
    assert len(Machine(jobs, secret).open(50)["items"]) == 2


def test_pause_and_the_same_request_twice(jobs, secret):
    m = Machine(jobs, secret)
    body = {"operator_id": "cloud", "max_jobs": 2}
    one, two = m.post("/v3/batches", "key-batch-1", **body), m.post("/v3/batches", "key-batch-1", **body)
    assert one == two and one[1]["resumed"] == 0
    assert m.post("/v3/batches", "key-batch-1", operator_id="cloud", max_jobs=3)[1]["error"] == "IDEMPOTENCY_KEY_REUSED"
    path = f"/v3/batches/{one[1]['batch_id']}/pause"
    assert m.post(path, reason="NO_IDEA")[1]["error"] == "BAD_REASON"
    assert m.post(path, reason="QUOTA")[1]["left"] == 2
    assert (browser(jobs)["last_outcome"], browser(jobs)["reason"]) == ("INTERRUPTED", "QUOTA")


@pytest.mark.parametrize(
    ("change", "code"),
    [({"mode": "LIVE"}, "MODE_MISMATCH"), ({"max_jobs": 51}, "MAX_JOBS_1_TO_50"), ({"operator_id": "other"}, "OPERATOR_MISMATCH")],
)  # fmt: skip
def test_bad_requests(jobs, secret, change, code):
    m = Machine(jobs, secret)
    assert m.post("/v3/batches", **({"operator_id": "cloud", "max_jobs": 5} | change))[1]["error"] == code


def test_scopes_and_unknown_tokens(jobs):
    small = db.scalar(jobs, "select issue_token('cloud', '{read}', 1)")
    m = Machine.__new__(Machine)
    m.conn, m.token = jobs, small
    assert m.post("/v3/batches", operator_id="cloud", max_jobs=1) == (403, {"error": "SCOPE_MISSING"})
    assert m.raw("aky_" + "0" * 64, "POST", "/v3/batches", ASK, "key-123456")[0] == 401


def test_the_database_itself_refuses_a_live_batch(jobs):
    token = db.one(jobs, "select issue_token('cloud', '{claim}', 1) as t")
    assert token
    with pytest.raises(psycopg.errors.CheckViolation):
        jobs.execute("insert into batches (operator_id, token_id, dry_run, max_jobs) select 'cloud', max(id), false, 1 from api_tokens")  # fmt: skip


def test_work_outside_a_batch_keeps_its_old_rule(jobs):
    token = db.scalar(jobs, "select issue_token('cloud', '{read,claim,pack,result}', 1)")
    m = Machine.__new__(Machine)
    m.conn, m.token = jobs, token
    item = db.one(jobs, "select job_id, revision from bridge_jobs(true) where status = 'READY_TO_APPLY' limit 1")
    lease = m.post(f"/v3/jobs/{item['job_id']}/claim", expected_revision=item["revision"], operator_id="cloud")[1]
    q = {"mode": "DRY_RUN", "expected_revision": item["revision"], "lease_id": lease["lease_id"], "fencing_token": lease["fencing_token"]}  # fmt: skip
    assert m.raw(token, "GET", f"/v3/jobs/{item['job_id']}/pack", q)[0] == 200
    jobs.execute(
        "update job_leases set acquired_at = now() - interval '1 hour', expires_at = now() - interval '1 minute'"
    )
    assert db.scalar(jobs, "select expire_leases()") == 1
    assert db.scalar(jobs, "select state from job_leases") == "UNCERTAIN"


def test_the_way_back(jobs, secret):
    Machine(jobs, secret).open()
    for name in ("0015_cv_packs_in_use", "0014_cv_lifecycle", "0013_motors_and_batches"):
        jobs.execute((ROOT / f"supabase/rollback/{name}.sql").read_text(encoding="utf-8"))
    jobs.commit()
    m = Machine(jobs, secret)
    assert m.raw(m.token, "GET", "/v3/doctor", {})[0] == 200
    assert m.post("/v3/batches", operator_id="cloud", max_jobs=1)[0] == 404
    for name in ("0013_motors_and_batches", "0014_cv_lifecycle", "0015_cv_packs_in_use"):
        jobs.execute((ROOT / f"supabase/migrations/{name}.sql").read_text(encoding="utf-8"))
    jobs.commit()
    channels.run(jobs, True)
    assert Machine(jobs, secret).open()["state"] == "DONE"
