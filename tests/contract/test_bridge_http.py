"""The Edge Function itself, run by Deno against the test database and a stand-in for the file service."""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

import demo
import pytest
import yaml

from aky_job_engine import database as db
from aky_job_engine.pipelines import bridge_test, classify, intake, submit, tailor
from aky_job_engine.settings import ROOT
from operators.core import platform
from operators.core.batch import BatchOperator
from operators.core.bridge_client import OperatorBridgeClient
from operators.core.config import OperatorConfig
from operators.core.form_portal import FormPortalSubmitter
from operators.core.synthetic_portal import SyntheticPortalServer

DENO = shutil.which("deno")
SPEC = yaml.safe_load((ROOT / "docs/bridge.openapi.yaml").read_text(encoding="utf-8"))


class Files(BaseHTTPRequestHandler):
    seen: list = []
    root = None

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        Files.seen.append((self.path, body, self.headers.get("apikey")))
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps({"signedURL": self.path.removeprefix("/storage/v1") + "?token=t"}).encode())

    def do_GET(self):  # the signed link itself
        path = self.path.split("?")[0].removeprefix("/storage/v1/object/sign/aky-private/")
        self.send_response(200)
        self.end_headers()
        self.wfile.write((Files.root / path).read_bytes())

    def log_message(self, *a):
        pass


@pytest.fixture
def server(conn, settings, tmp_path):
    if not DENO:
        if os.environ.get("CI"):
            pytest.fail("deno is required in CI")
        pytest.skip("deno not installed")
    demo.collect(conn)
    classify.run(conn)
    tailor.run(conn, settings)
    submit.run(conn, settings)
    token = db.scalar(conn, "select issue_token('pc', '{read,intake,claim,write_jd,pack,result}', 1)")
    conn.commit()
    Files.root = settings.var_dir / "storage"
    files = HTTPServer(("127.0.0.1", 0), Files)
    threading.Thread(target=files.serve_forever, daemon=True).start()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {**os.environ, "PORT": str(port), "SUPABASE_DB_URL": settings.database_url, "SUPABASE_SECRET_KEYS": '{"default": "sb_secret_x"}',
           "SUPABASE_URL": f"http://127.0.0.1:{files.server_port}"}  # fmt: skip
    log = open(tmp_path / "log", "w+")  # noqa: SIM115
    p = subprocess.Popen([DENO, "run", "--quiet", "--no-lock", "--allow-net", "--allow-env", str(ROOT / "supabase/functions/bridge/index.ts")],
                         env=env, stdout=log, stderr=log)  # fmt: skip

    def call(method, path, body=None, key=None, auth=token):
        req = urllib.request.Request(f"http://127.0.0.1:{port}/bridge{path}", method=method,
                                     data=None if body is None else json.dumps(body).encode(),
                                     headers={"Authorization": f"Bearer {auth}"} | ({"Idempotency-Key": key} if key else {}))  # fmt: skip
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    for _ in range(150):
        try:
            call("GET", "/v3/doctor")
            break
        except urllib.error.URLError:
            assert p.poll() is None, (tmp_path / "log").read_text()
            time.sleep(0.2)
    call.url = f"http://127.0.0.1:{port}/bridge"
    yield call, tmp_path / "log", token
    p.terminate()
    p.wait(10)
    files.shutdown()


def fits(name, body):
    """Every field the contract promises is there, and nothing it does not name."""
    schema = SPEC["components"]["schemas"][name]
    assert set(schema["required"]) <= set(body) <= set(schema["properties"]), (name, sorted(body))


def test_the_contract_over_http(server, conn):
    call, log, token = server
    status, doctor = call("GET", "/v3/doctor")
    assert (status, doctor["schema_version"], doctor["mode"]) == (200, "3.0", "DRY_RUN")
    fits("Doctor", doctor)
    status, page = call("GET", "/v3/queue?mode=DRY_RUN&limit=2")
    assert status == 200 and len(page["items"]) == 2
    fits("Queue", page)
    fits("QueueItem", page["items"][0])
    fits("Status", call("GET", "/v3/status?mode=DRY_RUN")[1])
    item = page["items"][0]
    base = {"mode": "DRY_RUN", "schema_version": "3.0"}
    body = base | {"expected_revision": item["revision"], "operator_id": "pc"}
    path = f"/v3/jobs/{item['job_id']}"
    status, lease = call("POST", f"{path}/claim", body, "key-claim-1")
    assert status == 200
    fits("Lease", lease)
    q = f"mode=DRY_RUN&lease_id={lease['lease_id']}&fencing_token={lease['fencing_token']}&expected_revision={item['revision']}"
    status, pack = call("GET", f"{path}/pack?{q}")
    assert status == 200
    fits("Pack", pack)
    assert all("/storage/v1/object/sign/aky-private/jobs/" in f["url"] and "path" not in f for f in pack["files"])
    assert Files.seen[-1][1] == {"expiresIn": 300} and Files.seen[-1][2] == "sb_secret_x"
    done = base | {"lease_id": lease["lease_id"], "fencing_token": lease["fencing_token"], "expected_revision": item["revision"],
                   "outcome": "SUBMITTED_UNVERIFIED", "receipt": None, "observed_at": "2026-12-31T07:00:00Z"}  # fmt: skip
    assert call("POST", f"{path}/result", done)[1]["error"] == "IDEMPOTENCY_KEY_MISSING"
    assert call("POST", f"{path}/result", done, "key-result-1")[0] == 200
    assert call("POST", f"{path}/result", done, "key-result-1")[0] == 200  # a retry after a lost answer
    assert db.scalar(conn, "select count(*) from applications where state = 'SUBMITTED_UNVERIFIED'") == 1
    assert call("GET", "/v3/doctor", auth="aky_" + "0" * 64)[0] == 401
    assert call("GET", "/v3/doctor", auth="x")[0] == 401
    assert call("GET", "/v3/jobs/1/../../secret")[0] == 404
    text = log.read_text()
    assert '"status":200' in text
    for secret in (token, "sb_secret", item["title"], item["company"], "Alex_Example", "http"):
        assert secret not in text


def test_every_path_of_the_contract_exists():
    want = {
        "/v3/token",
        "/v3/doctor",
        "/v3/queue",
        "/v3/intake",
        "/v3/status",
        "/v3/batches",
        "/v3/batches/{id}/pause",
        "/v3/intake/batch",
        "/v3/documents/request",
        "/v3/documents/{id}",
        "/v3/flow",
    } | {
        f"/v3/jobs/{{id}}/{x}"
        for x in (
            "claim",
            "heartbeat",
            "jd",
            "pack",
            "result",
            "release",
            "submitting",
            "handoff",
            "channels",
            "answers",
        )
    }
    assert set(SPEC["paths"]) == want and SPEC["info"]["version"] == "3.0"


def test_the_readiness_test_passes_and_leaves_no_trace(server, conn, allow_loopback_httpx):
    call, log, _ = server
    out = bridge_test.run(conn, call.url, loopback=True)
    assert set(out["checks"].values()) == {"PASS"}, out["checks"]
    assert len(out["checks"]) >= 25
    assert db.scalar(conn, "select count(*) from job_leases where state <> 'RELEASED'") == 0
    assert (
        db.scalar(
            conn,
            "select count(*) from api_tokens where operator_id = %s and revoked_at is null",
            (bridge_test.OPERATOR,),
        )
        == 0
    )
    assert "aky_" not in json.dumps(out) and "aky_" not in log.read_text()
    seen = bridge_test.counters(conn)
    assert seen["mixed"] == {"real_receipt_in_dry_run": 0, "simulated_receipt_in_live": 0}
    assert "aky_" not in json.dumps(seen)


def test_the_readiness_test_refuses_a_live_bridge(conn):
    conn.execute("update automation_state set bridge_mode = 'LIVE'")
    with pytest.raises(RuntimeError, match="BRIDGE_IS_NOT_IN_DRY_RUN"):
        bridge_test.run(conn, "https://p.example")


def test_a_service_identity_over_http(server, conn, allow_loopback_httpx):
    call, log, _ = server
    bridge_test.run_auth(conn, call.url, loopback=True)
    # the same test two hours later: what the first one left must not get in the way
    conn.execute(
        "update access_tokens set created_at = created_at - interval '2 hours', expires_at = expires_at - interval '2 hours'"
    )
    conn.commit()
    out = bridge_test.run_auth(conn, call.url, loopback=True)
    assert set(out["checks"].values()) == {"PASS"}, out["checks"]
    assert len(out["checks"]) >= 21
    assert "aky_" not in json.dumps(out) and "aky_" not in log.read_text()
    secret = db.scalar(conn, "select create_service('cloud')")
    conn.commit()
    status, grant = call(
        "POST", "/v3/token", {"mode": "DRY_RUN", "schema_version": "3.0", "operator_id": "cloud"}, auth=secret
    )
    assert status == 200 and 1700 < grant["expires_in"] <= 1800
    fits("AccessToken", grant)
    assert db.scalar(conn, "select count(*) from audit_log where safe_metadata::text ~ 'aky_[0-9a-f]'") == 0
    assert secret not in json.dumps(bridge_test.counters(conn))


def test_the_batch_check_passes_and_leaves_no_trace(server, conn, allow_loopback_httpx):
    call, log, _ = server
    for _ in range(2):  # a second run must not trip over what the first one left
        out = bridge_test.run_batch(conn, call.url, loopback=True)
        assert set(out["checks"].values()) == {"PASS"}, out["checks"]
    assert len(out["checks"]) >= 16
    assert db.scalar(conn, "select count(*) from applications where channel = 'BROWSER'") == 0
    assert db.scalar(conn, "select count(*) from batches where state = 'OPEN'") == 0
    seen = db.one(conn, "select effective, runs_7d from motor_status() where motor = 'browser'")
    assert seen == {"effective": "READY", "runs_7d": 0}  # a test is no motor run
    assert "aky_" not in json.dumps(out) and "aky_" not in log.read_text()


def test_the_standard_start_over_http_with_an_end_in_the_middle(server, conn, allow_loopback_httpx):
    """The operator's own batch code, the deployed function, the real documents and the synthetic portal."""
    call, _, _ = server
    secret = db.scalar(conn, "select create_service('cloud')")
    conn.execute("update applications set channel = 'BROWSER'")
    conn.commit()
    config = OperatorConfig(call.url, operator_id="cloud", service_secret=secret, allow_insecure_loopback=True)
    with SyntheticPortalServer() as portal:
        wanted = [r["job_id"] for r in conn.execute("select job_id from applications order by job_id").fetchall()]
        conn.commit()
        portal.state.questions[str(wanted[0])] = [{"label": "Notice period"}]
        portal.state.faults[str(wanted[1])] = "captcha"
        asked = iter([None])
        with OperatorBridgeClient(config) as first:
            one = BatchOperator(
                first, FormPortalSubmitter(portal.base_url), should_stop=lambda: next(asked, "QUOTA")
            ).run()
        with OperatorBridgeClient(config) as second:
            two = BatchOperator(second, FormPortalSubmitter(portal.base_url)).run()
        assert len(portal.state.submitted_jobs) == 2
    assert (one.state, one.code, len(one.jobs), one.left) == ("PAUSED", "QUOTA", 1, 3)
    assert (two.state, two.resumed, len(two.jobs)) == ("DONE", True, 3), two
    assert one.simulated + two.simulated == {"applied_confirmed": 2, "handoff": 2}
    assert two.counters["REAL"]["confirmed"] == 0 and two.real_applications == 0
    assert db.scalar(conn, "select count(*) from form_questions where answered_at is null") == 1
    assert db.scalar(conn, "select count(*) from applications where channel_reason = 'GATE_CAPTCHA'") == 1
    batch = call("POST", "/v3/batches", {"mode": "DRY_RUN", "schema_version": "3.0", "operator_id": "pc", "max_jobs": 3}, "key-batch-9")[1]  # fmt: skip
    fits("Batch", batch)


def test_motor_b_from_intake_to_delivery(server, conn, settings, allow_loopback_httpx):
    call, _, _ = server
    out = bridge_test.run_chain(conn, call.url, settings, loopback=True)
    assert set(out["checks"].values()) == {"PASS"}, out["checks"]
    assert out["states"] == ["JD_READY", "SCORED", "CV_REQUESTED", "MANUAL_HANDOFF"]
    assert out["real_applications"] == 0
    assert db.scalar(conn, "select status from job_postings where title = 'Project Controls Manager' order by id desc limit 1") == "CLOSED"  # fmt: skip
    assert db.scalar(conn, "select count(*) from manual_actions m join job_postings j on j.id = m.job_id where j.status = 'CLOSED' and m.resolved_at is null") == 0  # fmt: skip


def test_the_operator_command_runs_motor_b_over_http(server, conn, settings, tmp_path, allow_loopback_httpx):
    call, _, token = server
    folder = tmp_path / "postings"
    folder.mkdir()
    (folder / "one.json").write_text(json.dumps({
        "source": "other", "external_id": "x1", "employer": "Delivery Demo", "title": "Project Controls Manager",
        "location": "Istanbul, Türkiye", "url": "https://example.com/jobs/x1", "full_text": bridge_test.CHAIN_TEXT,
        "requirements": "P6", "language": "en", "assessment": "fits", "application_channel": "MANUAL"}))  # fmt: skip
    config = OperatorConfig(call.url, token, operator_id="pc", allow_insecure_loopback=True)

    def engine(_seconds):  # the hosted run that the intake asks for
        intake.drain(conn)
        classify.run(conn)
        tailor.run(conn, settings)
        submit.hand_out(conn, settings)
        conn.commit()

    with OperatorBridgeClient(config) as bridge:
        assert platform.intake(bridge, folder)["accepted"] == 1
        out = platform.collect(bridge, tmp_path / "packages", 1, sleep=engine)
    (package,) = out["delivery"]["packages"]
    assert package["files"] == 4 and out["pending"] == 0 and out["manual_handoff"] == [package["job_id"]]
    (manifest,) = (tmp_path / "packages").rglob("manifest.json")
    assert json.loads(manifest.read_text())["job_id"] == package["job_id"]
