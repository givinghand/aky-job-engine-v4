"""The acceptance table of the integration contract 3.0, against the SQL function that decides everything."""

from __future__ import annotations

import dataclasses
import json
import threading
import uuid

import demo
import pytest
from psycopg.errors import InsufficientPrivilege

from aky_job_engine import database as db
from aky_job_engine.pipelines import classify, discover, intake, reconcile, submit, tailor
from aky_job_engine.state.transitions import APPLICATION

ALL = ["read", "intake", "claim", "write_jd", "pack", "result"]
TEXT = (
    "Construction contracts for industrial buildings, FIDIC, claims, cost control and stakeholder reports in our Istanbul office. "
    * 6
)
NOW = "2026-12-31T07:00:00Z"


class Agent:
    def __init__(self, conn, operator="pc", scopes=ALL, mode="DRY_RUN", world="DRY_RUN"):
        self.conn, self.operator, self.mode = conn, operator, mode
        self.token = db.scalar(conn, "select issue_token(%s, %s, 1, %s)", (operator, scopes, world))
        conn.commit()

    def call(self, method, path, query=None, body=None, key=None, conn=None):
        c = conn or self.conn
        out = db.scalar(c, "select bridge(%s,%s,%s,%s,%s,%s)",
                        (self.token, method, path, json.dumps(query or {}), json.dumps(body or {}), key))  # fmt: skip
        c.commit()
        return out["status"], out["body"]

    def get(self, path, **query):
        return self.call("GET", path, {"mode": self.mode} | query)

    def post(self, path, key=None, **body):
        return self.call(
            "POST", path, None, {"mode": self.mode, "schema_version": "3.0"} | body, key or uuid.uuid4().hex
        )

    def claim(self, job, revision, **k):
        return self.post(f"/v3/jobs/{job}/claim", expected_revision=revision, operator_id=self.operator, **k)

    def take(self, job, revision):
        status, lease = self.claim(job, revision)
        assert status == 200, lease
        return {"lease_id": lease["lease_id"], "fencing_token": lease["fencing_token"], "expected_revision": revision}

    def result(self, job, held, outcome, **k):
        return self.post(f"/v3/jobs/{job}/result", **held, outcome=outcome, observed_at=NOW, **k)


SIM = {"id": "SIM-1", "kind": "SIMULATED"}


@pytest.fixture
def ready(conn, settings):
    """Demo postings with their documents. Returns an agent and the first queue item."""
    demo.collect(conn)
    classify.run(conn)
    tailor.run(conn, settings)
    submit.run(conn, settings)
    agent = Agent(conn)
    status, page = agent.get("/v3/queue")
    assert status == 200 and len(page["items"]) == 4
    return agent, page["items"][0]


def state(conn, job):
    return db.scalar(conn, "select status from bridge_jobs(true) where job_id = %s", (job,))


def test_the_whole_way_from_queue_to_receipt(conn, ready):
    agent, item = ready
    assert set(item) == {"job_id", "title", "company", "url", "location", "status", "score", "revision"}
    job = item["job_id"]
    held = agent.take(job, item["revision"])
    assert state(conn, job) == "CLAIMED"
    status, pack = agent.get(f"/v3/jobs/{job}/pack", **held)
    assert (
        status == 200
        and pack["master"] == "V18"
        and {f["kind"] for f in pack["_files"]} >= {"cv_pdf", "cover_letter_pdf"}
    )
    assert all(len(f["sha256"]) == 64 for f in pack["_files"])
    assert agent.result(job, held, "APPLIED_CONFIRMED", receipt=SIM)[0] == 200
    app = db.one(conn, "select * from applications where job_id = %s", (job,))
    assert (app["state"], app["confirmation_source"], app["dry_run"]) == ("APPLIED_CONFIRMED", "SIMULATED", True)
    assert state(conn, job) == "APPLIED_CONFIRMED"
    assert agent.claim(job, item["revision"])[1]["error"] == "NOT_CLAIMABLE_APPLIED_CONFIRMED"


def test_two_agents_one_winner(conn, ready, settings):
    agent, item = ready
    other = Agent(conn, "laptop")
    gate, got = threading.Barrier(2), []

    def go(a):
        with db.connect(settings) as c:
            body = {
                "mode": "DRY_RUN",
                "schema_version": "3.0",
                "expected_revision": item["revision"],
                "operator_id": a.operator,
            }
            gate.wait()
            got.append(a.call("POST", f"/v3/jobs/{item['job_id']}/claim", None, body, uuid.uuid4().hex, c))

    threads = [threading.Thread(target=go, args=(a,)) for a in (agent, other)]
    [t.start() for t in threads]
    [t.join(30) for t in threads]
    assert sorted(s for s, _ in got) == [200, 409]
    assert next(b for s, b in got if s == 409)["error"] == "LEASE_HELD"


def test_a_late_agent_cannot_write_and_the_next_has_a_higher_number(conn, ready):
    agent, item = ready
    job, rev = item["job_id"], item["revision"]
    old = agent.take(job, rev)
    conn.execute("update job_leases set expires_at = now() - interval '1 second'")
    assert agent.result(job, old, "SUBMITTED_UNVERIFIED") == (409, {"error": "LEASE_LOST"})
    new = Agent(conn, "laptop").take(job, rev)
    assert new["fencing_token"] > old["fencing_token"]
    assert agent.get(f"/v3/jobs/{job}/pack", **old)[0] == 409
    assert agent.get(f"/v3/jobs/{job}/pack", **new)[0] == 409  # someone else's lease


def test_an_agent_that_vanished_with_the_pack_is_never_repeated(conn, ready, settings):
    agent, item = ready
    job, rev = item["job_id"], item["revision"]
    held = agent.take(job, rev)
    assert agent.get(f"/v3/jobs/{job}/pack", **held)[0] == 200
    conn.execute("update job_leases set expires_at = now() - interval '1 second'")
    assert agent.claim(job, rev) == (409, {"error": "NEEDS_RECONCILIATION"})
    reconcile.run(conn, settings)
    assert agent.claim(job, rev) == (409, {"error": "NEEDS_RECONCILIATION"})
    app = db.scalar(
        conn, "select application_id from manual_actions where reason = 'CHECK_RECEIPT' and resolved_at is null"
    )
    submit.not_submitted(conn, app, "owner")
    assert agent.claim(job, rev)[0] == 200


def test_unknown_outcome_goes_to_a_person(conn, ready):
    agent, item = ready
    job, rev = item["job_id"], item["revision"]
    held = agent.take(job, rev)
    assert agent.result(job, held, "SUBMITTED_UNVERIFIED")[1]["error"] == "PACK_NOT_TAKEN"
    agent.get(f"/v3/jobs/{job}/pack", **held)
    assert agent.result(job, held, "SUBMITTED_UNVERIFIED")[0] == 200
    assert agent.claim(job, rev) == (409, {"error": "NEEDS_RECONCILIATION"})
    assert db.scalar(conn, "select count(*) from manual_actions where reason = 'CHECK_RECEIPT'") == 1
    second = agent.get("/v3/queue")[1]["items"][0]
    held = agent.take(second["job_id"], second["revision"])
    assert (
        agent.post(f"/v3/jobs/{second['job_id']}/release", **held, reason="UNCERTAIN")[1]["state"] == "RECONCILIATION"
    )
    assert agent.claim(second["job_id"], second["revision"])[1]["error"] == "NEEDS_RECONCILIATION"


def test_the_same_key_answers_the_same_and_another_payload_is_refused(conn, ready):
    agent, item = ready
    first = agent.claim(item["job_id"], item["revision"], key="claim-key-1")
    assert agent.claim(item["job_id"], item["revision"], key="claim-key-1") == first
    assert agent.claim(item["job_id"], item["revision"] + 1, key="claim-key-1") == (
        409,
        {"error": "IDEMPOTENCY_KEY_REUSED"},
    )
    assert db.scalar(conn, "select count(*) from job_leases") == 1


def test_new_text_makes_the_old_pack_worthless(conn, ready, settings):
    agent, item = ready
    job, rev = item["job_id"], item["revision"]
    held = agent.take(job, rev)
    status, out = agent.post(
        f"/v3/jobs/{job}/jd", **held, source_url="https://x.example/1", observed_at=NOW, full_text=TEXT
    )
    assert status == 200 and out["revision"] == rev + 1
    assert agent.claim(job, rev)[1]["error"] == "REVISION_CHANGED"
    assert agent.claim(job, rev + 1)[1]["error"] == "NOT_CLAIMABLE_DISCOVERED"
    classify.run(conn)
    assert state(conn, job) == "SHORTLISTED"  # judged again, but the old documents do not count
    tailor.run(conn, settings)
    submit.run(conn, settings)
    assert state(conn, job) == "READY_TO_APPLY"
    held = agent.take(job, rev + 1)
    assert agent.get(f"/v3/jobs/{job}/pack", **held)[1]["cv_version"] == 2
    row = db.one(conn, "select * from job_postings where id = %s", (job,))
    assert row["jd_origin"] == "LOCAL_AGENT"
    assert row["description_hash"] == discover.digest(row["title"], row["location"], row["description"])


def test_a_pack_that_went_stale_during_the_lease_is_not_given_out(conn, ready):
    agent, item = ready
    job, rev = item["job_id"], item["revision"]
    held = agent.take(job, rev)
    conn.execute("update job_postings set description_hash = 'other' where id = %s", (job,))
    assert agent.get(f"/v3/jobs/{job}/pack", **held)[1]["error"] == "REVISION_CHANGED"
    assert agent.get(f"/v3/jobs/{job}/pack", **held | {"expected_revision": rev + 1})[1]["error"] == "PACK_STALE"


def test_one_job_from_two_channels_is_one_application(conn, settings, monkeypatch):
    monkeypatch.setenv("SEARCH_AREAS", "ISTANBUL")
    agent = Agent(conn)
    job = {"title": "Contracts Manager", "employer": "Demo Yapı", "location": "Istanbul", "observed_at": NOW, "full_text": TEXT, "requisition_id": "R-77"}  # fmt: skip
    for source, url in (
        ("linkedin", "https://www.linkedin.com/jobs/view/4123456789"),
        ("company_site", "https://demo.example/jobs/77"),
    ):
        assert agent.post("/v3/intake", source=source, url=url, **job)[0] == 202
    assert agent.get("/v3/status")[1]["intake_waiting"] == 2
    out = intake.drain(conn)
    assert (out["new"], out["duplicate"]) == (1, 1)
    classify.run(conn)
    tailor.run(conn, settings)
    submit.run(conn, settings)
    assert (
        db.scalar(conn, "select count(*) from applications")
        == 1
        == db.scalar(conn, "select count(*) from source_aliases")
    )
    assert len(agent.get("/v3/queue")[1]["items"]) == 1


def test_a_similar_job_waits_for_a_person(conn, monkeypatch):
    monkeypatch.setenv("SEARCH_AREAS", "ISTANBUL")
    agent = Agent(conn)
    job = {"title": "Contracts Manager", "employer": "Demo Yapı", "location": "Istanbul", "observed_at": NOW}
    agent.post(
        "/v3/intake", source="linkedin", url="https://www.linkedin.com/jobs/view/4123456789", full_text=TEXT, **job
    )
    agent.post(
        "/v3/intake", source="company_site", url="https://demo.example/jobs/77", full_text="Tower B. " + TEXT, **job
    )
    intake.drain(conn)
    assert classify.run(conn) == {"SHORTLISTED": 1, "REVIEW_REQUIRED": 1, "FILTERED_OUT": 0}


def test_title_only_and_quantity_jobs_have_no_pack(conn, settings, monkeypatch):
    monkeypatch.setenv("SEARCH_AREAS", "ISTANBUL")
    agent = Agent(conn)
    base = {"source": "linkedin", "employer": "Demo Yapı", "location": "Istanbul", "observed_at": NOW}
    agent.post("/v3/intake", url="https://www.linkedin.com/jobs/view/4123456789", title="Contracts Manager", **base)
    agent.post(
        "/v3/intake",
        url="https://www.linkedin.com/jobs/view/4123456780",
        title="Quantity Surveyor",
        full_text=TEXT,
        **base,
    )
    intake.drain(conn)
    classify.run(conn)
    assert tailor.run(conn, settings)["cv_built"] == 0
    (item,) = agent.get("/v3/queue")[1]["items"]
    assert item["status"] == "NEEDS_JD"
    held = agent.take(item["job_id"], item["revision"])
    assert agent.get(f"/v3/jobs/{item['job_id']}/pack", **held)[1]["error"] == "NEEDS_JD"
    short = agent.post(
        f"/v3/jobs/{item['job_id']}/jd",
        **held,
        source_url="https://x.example/1",
        observed_at=NOW,
        full_text="too short",
    )
    assert short == (422, {"error": "TEXT_TOO_SHORT"})


@pytest.mark.parametrize(
    ("scopes", "method", "path"),
    [
        (["read"], "POST", "/v3/intake"),
        (["read"], "POST", "/v3/jobs/1/claim"),
        (["read", "claim"], "GET", "/v3/jobs/1/pack"),
        (["claim"], "GET", "/v3/queue"),
        (["read", "claim", "pack"], "POST", "/v3/jobs/1/result"),
    ],
)
def test_scope_is_needed_for_each_step(conn, scopes, method, path):
    agent = Agent(conn, scopes=scopes)
    assert agent.call(method, path, {"mode": "DRY_RUN"}, {}, uuid.uuid4().hex) == (403, {"error": "SCOPE_MISSING"})


def test_tokens_end(conn, ready):
    agent, _ = ready
    assert db.scalar(conn, "select revoke_tokens('pc')") == 1
    assert agent.get("/v3/queue")[0] == 401
    late = Agent(conn, "late")
    conn.execute(
        "update api_tokens set created_at = now() - interval '2 hours', expires_at = now() - interval '1 hour' where operator_id = 'late'"
    )
    assert late.get("/v3/doctor")[0] == 401
    assert db.scalar(conn, "select count(*) from api_tokens where left(token_hash, 3) = 'aky'") == 0
    busy = Agent(conn, "busy")
    assert [busy.get("/v3/doctor")[0] for _ in range(61)][-1] == 429


def test_stop_ends_every_step_but_a_report(conn, ready):
    agent, item = ready
    job = item["job_id"]
    held = agent.take(job, item["revision"])
    agent.get(f"/v3/jobs/{job}/pack", **held)
    conn.execute("update automation_state set global_state = 'STOPPED'")
    assert agent.get("/v3/doctor")[1]["stopped"] is True
    second = agent.get("/v3/queue")[1]["items"][0]
    assert agent.claim(second["job_id"], second["revision"]) == (403, {"error": "STOPPED"})
    assert agent.get(f"/v3/jobs/{job}/pack", **held) == (403, {"error": "STOPPED"})
    assert agent.post(f"/v3/jobs/{job}/heartbeat", **held) == (403, {"error": "STOPPED"})
    assert agent.result(job, held, "SUBMITTED_UNVERIFIED")[0] == 200  # what happened is still recorded


def test_dry_and_live_never_mix(conn, ready, settings):
    agent, item = ready
    job = item["job_id"]
    agent.mode = "LIVE"
    assert agent.get("/v3/queue") == (403, {"error": "MODE_MISMATCH"})
    agent.mode = "DRY_RUN"
    held = agent.take(job, item["revision"])
    agent.get(f"/v3/jobs/{job}/pack", **held)
    real = agent.result(job, held, "APPLIED_CONFIRMED", receipt={"id": "R-1", "kind": "PORTAL_ID"})
    assert real == (422, {"error": "DRY_RUN_TAKES_ONLY_SIM_RECEIPTS"})
    # the live world starts empty and takes no simulated receipt
    conn.execute("update automation_state set bridge_mode = 'LIVE'")
    # LIVE documents need a ready browser motor (test_safeguards); say it is, to try what comes after
    conn.execute("insert into live_readiness (motor, ready) values ('browser', true)")
    agent.mode = "LIVE"
    # a DRY_RUN token does not follow the bridge into the live world, whatever it asks
    assert agent.get("/v3/queue") == agent.get("/v3/doctor") == (403, {"error": "MODE_MISMATCH"})
    assert agent.claim(job, item["revision"]) == (403, {"error": "MODE_MISMATCH"})
    agent = Agent(conn, mode="LIVE", world="LIVE")
    assert agent.get("/v3/queue")[1]["items"] == []
    live = dataclasses.replace(settings, dry_run=False, candidate_email="p@example.com", candidate_phone="+90 000")
    from aky_job_engine.adapters.storage import LocalStorage

    tailor.run(conn, live, store=LocalStorage(settings.var_dir))
    submit.run(conn, live)
    held = agent.take(job, item["revision"])
    agent.get(f"/v3/jobs/{job}/pack", **held)
    assert agent.result(job, held, "APPLIED_CONFIRMED", receipt=SIM)[1]["error"] == "BAD_RECEIPT"
    assert agent.result(job, held, "APPLIED_CONFIRMED")[1]["error"] == "RECEIPT_MISSING"
    word = {"id": "seen on screen", "kind": "USER_CONFIRMED"}
    assert agent.result(job, held, "APPLIED_CONFIRMED", receipt=word)[1]["error"] == "USER_DID_NOT_CONFIRM"
    assert agent.result(job, held, "APPLIED_CONFIRMED", receipt=word | {"user_confirmed": True})[0] == 200


def test_cursor_walks_the_queue_once(conn, ready):
    agent, _ = ready
    seen, cursor = [], {}
    while True:
        _, page = agent.get("/v3/queue", limit="1", **cursor)
        seen += [i["job_id"] for i in page["items"]]
        if not page["next_cursor"]:
            break
        cursor = {"cursor": page["next_cursor"]}
    assert len(seen) == 4 == len(set(seen))
    assert agent.get("/v3/queue", limit="11")[0] == 422


def test_questions_and_closed_jobs(conn, ready):
    agent, item = ready
    job = item["job_id"]
    held = agent.take(job, item["revision"])
    assert agent.result(job, held, "WAITING_USER")[0] == 200
    assert state(conn, job) == "WAITING_USER"
    held = agent.take(job, item["revision"])
    until = agent.post(f"/v3/jobs/{job}/heartbeat", **held)
    assert until[0] == 200 and until[1]["expires_at"]
    assert agent.result(job, held, "CLOSED")[0] == 200
    assert state(conn, job) == "CLOSED"
    assert db.scalar(conn, "select count(*) from manual_actions where job_id = %s and resolved_at is null", (job,)) == 0


def test_the_audit_and_refusals_hold_no_personal_data(conn, ready):
    agent, item = ready
    held = agent.take(item["job_id"], item["revision"])
    agent.get(f"/v3/jobs/{item['job_id']}/pack", **held)
    agent.result(item["job_id"], held, "SUBMITTED_UNVERIFIED")
    agent.post("/v3/intake", source="x", url="nope", title="secret-title")
    rows = conn.execute("select safe_metadata::text as m from audit_log where actor like 'agent:%'").fetchall()
    assert len(rows) >= 4
    for r in rows:
        assert not any(
            x in r["m"]
            for x in (agent.token, item["title"], item["company"], "Alex_Example", "secret-title", "https://")
        )


def test_the_http_role_can_call_one_function_only(conn, ready):
    agent, _ = ready
    conn.execute("set role aky_bridge")
    conn.commit()
    assert agent.get("/v3/doctor")[0] == 200
    for sql in ("select 1 from aky.applications", "select 1 from aky.api_tokens", "select aky.issue_token('x', '{read}')", "select aky.bridge_core('', 'GET', '/v3/doctor', '{}', '{}', null)",
                "update aky.automation_state set global_state = 'RUNNING'", "select * from aky.bridge_jobs(true)"):  # fmt: skip
        with pytest.raises(InsufficientPrivilege):
            conn.execute(sql)
        conn.rollback()
    conn.execute("reset role")
    conn.commit()


def test_the_bridge_uses_only_transitions_the_engine_knows():
    assert "SUBMITTED_UNVERIFIED" in APPLICATION["MANUAL_ONLY"] and "CLOSED" in APPLICATION["MANUAL_ONLY"]
    assert "APPLIED_CONFIRMED" in APPLICATION["SUBMITTED_UNVERIFIED"]
