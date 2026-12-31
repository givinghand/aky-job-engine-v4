"""Bridge V3 contract tests for OperatorBridgeClient (mock HTTP + real Deno Edge Function)."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import demo
import httpx
import pytest

from aky_job_engine import database as db
from aky_job_engine.pipelines import classify, submit, tailor
from aky_job_engine.settings import ROOT
from operators.core.bridge_client import (
    BridgeAuthError,
    BridgeConflictError,
    BridgeDegradedError,
    BridgeModeMismatchError,
    BridgeRateLimitError,
    BridgeScopeError,
    BridgeStoppedError,
    BridgeValidationError,
    OperatorBridgeClient,
    PackFile,
)
from operators.core.config import OperatorConfig, OperatorMode, RuntimeTarget
from operators.core.pdf_upload import generate_synthetic_v18_sized_pdf

SYNTHETIC_TOKEN = "aky_" + ("0" * 64)
NOW = "2026-12-31T12:00:00Z"
LONG_JD = (
    "Senior Cloud Automation Engineer responsible for contracts, commercial controls, "
    "deterministic pipeline verification, and compliance auditing in cloud environments. " * 6
)


def _cfg(
    *,
    url: str = "https://example.supabase.co/functions/v1/bridge",
    token: str = SYNTHETIC_TOKEN,
    mode: OperatorMode = OperatorMode.DRY_RUN,
    operator_id: str = "cloud-op",
    allow_loopback: bool = False,
) -> OperatorConfig:
    return OperatorConfig(
        bridge_url=url,
        bridge_token=token,
        operator_id=operator_id,
        mode=mode,
        runtime=RuntimeTarget.CLOUD,
        allow_insecure_loopback=allow_loopback,
        max_retries=2,
        max_retry_wait_seconds=5.0,
    )


def test_all_bridge_endpoints_and_headers():
    seen: list[tuple[str, str, dict[str, str], dict | None]] = []
    pdf_bytes = generate_synthetic_v18_sized_pdf(target_min_bytes=4096)
    pdf_hash = hashlib.sha256(pdf_bytes).hexdigest()

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode()) if request.content else None
        seen.append((request.method, request.url.path, dict(request.headers), body))
        hdr = {"x-schema-version": "3.0"}
        p = request.url.path
        if p.endswith("/v3/doctor"):
            return httpx.Response(
                200,
                headers=hdr,
                json={
                    "mode": "DRY_RUN",
                    "schema_version": "3.0",
                    "stopped": False,
                    "server_time": NOW,
                    "operator_id": "cloud-op",
                    "scopes": ["read", "intake", "claim", "write_jd", "pack", "result"],
                    "token_expires_at": "2027-01-01T00:00:00Z",
                },
            )
        if p.endswith("/v3/queue"):
            return httpx.Response(200, headers=hdr, json={"items": [], "next_cursor": None})
        if p.endswith("/v3/status"):
            return httpx.Response(
                200,
                headers=hdr,
                json={
                    "mode": "DRY_RUN",
                    "jobs": {},
                    "active_leases": 0,
                    "needs_reconciliation": 0,
                    "intake_waiting": 0,
                },
            )
        if p.endswith("/v3/intake"):
            return httpx.Response(202, headers=hdr, json={"intake_id": 7, "state": "ACCEPTED"})
        if p.endswith("/v3/jobs/42/claim"):
            return httpx.Response(
                200,
                headers=hdr,
                json={
                    "job_id": 42,
                    "application_id": 99,
                    "lease_id": "11111111-1111-4111-8111-111111111111",
                    "expires_at": "2027-01-01T00:15:00Z",
                    "fencing_token": 5,
                    "revision": 2,
                    "work": "READY_TO_APPLY",
                },
            )
        if p.endswith("/v3/jobs/42/heartbeat"):
            return httpx.Response(
                200,
                headers=hdr,
                json={"lease_id": "11111111-1111-4111-8111-111111111111", "expires_at": "2027-01-01T00:30:00Z"},
            )
        if p.endswith("/v3/jobs/42/jd"):
            return httpx.Response(
                200, headers=hdr, json={"job_id": 42, "revision": 3, "status": "DISCOVERED", "lease": "DONE"}
            )
        if p.endswith("/v3/jobs/42/pack"):
            return httpx.Response(
                200,
                headers=hdr,
                json={
                    "job_id": 42,
                    "application_id": 99,
                    "revision": 2,
                    "apply_url": "https://portal.example.invalid/jobs/42",
                    "cv_version": 1,
                    "master": "V18",
                    "content_hash": "abc123",
                    "expires_at": "2027-01-01T00:05:00Z",
                    "files": [
                        {
                            "kind": "cv_pdf",
                            "name": "Example_CV.pdf",
                            "sha256": pdf_hash,
                            "url": "https://example.supabase.co/storage/v1/object/sign/aky-private/jobs/42/v1/cv.pdf?token=t",
                        }
                    ],
                },
            )
        if "/storage/v1/object/sign/" in p:
            return httpx.Response(200, content=pdf_bytes)
        if p.endswith("/v3/jobs/42/result"):
            return httpx.Response(
                200, headers=hdr, json={"job_id": 42, "application_id": 99, "status": "APPLIED_CONFIRMED"}
            )
        if p.endswith("/v3/jobs/42/release"):
            return httpx.Response(200, headers=hdr, json={"job_id": 42, "state": "RELEASED"})
        return httpx.Response(404, headers=hdr, json={"error": "UNKNOWN_PATH"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with OperatorBridgeClient(_cfg(), client=client) as bridge:
        doc = bridge.doctor()
        assert doc["mode"] == "DRY_RUN" and doc["schema_version"] == "3.0"
        assert bridge.queue(limit=5)["items"] == []
        assert bridge.status()["active_leases"] == 0
        assert (
            bridge.intake(
                source="company_site",
                url="https://example.invalid/jobs/1",
                title="Contracts Manager",
                employer="Example Co",
                observed_at=NOW,
            )["state"]
            == "ACCEPTED"
        )
        lease = bridge.claim(42, 2)
        assert lease.fencing_token == 5
        assert bridge.heartbeat(42, lease.lease_id, lease.fencing_token)["lease_id"] == lease.lease_id
        assert (
            bridge.update_jd(
                42,
                lease.lease_id,
                lease.fencing_token,
                2,
                source_url="https://example.invalid/jobs/42",
                observed_at=NOW,
                full_text=LONG_JD,
            )["revision"]
            == 3
        )
        pack = bridge.fetch_pack(42, lease.lease_id, lease.fencing_token, 2)
        assert pack.master == "V18" and len(pack.files) == 1
        downloaded = bridge.download_pack_file(pack.files[0])
        assert downloaded == pdf_bytes
        res = bridge.report_result(
            42,
            lease.lease_id,
            lease.fencing_token,
            2,
            outcome="APPLIED_CONFIRMED",
            observed_at=NOW,
            receipt={"id": "SIM-123", "kind": "SIMULATED"},
        )
        assert res["status"] == "APPLIED_CONFIRMED"
        rel = bridge.release(42, lease.lease_id, lease.fencing_token, reason="STOPPED_BEFORE_SUBMIT")
        assert rel["state"] == "RELEASED"

    # Every POST carried Bearer auth and Idempotency-Key.
    for method, path, headers, _ in seen:
        if "/v3/" in path:
            assert headers.get("authorization") == f"Bearer {SYNTHETIC_TOKEN}"
            if method == "POST":
                assert len(headers.get("idempotency-key", "")) >= 8


def test_retry_only_on_429_and_503_with_same_idempotency_key():
    keys: list[str] = []
    waits: list[float] = []
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        keys.append(request.headers.get("idempotency-key", ""))
        if calls == 1:
            return httpx.Response(
                429, headers={"x-schema-version": "3.0", "retry-after": "2"}, json={"error": "RATE_LIMIT"}
            )
        if calls == 2:
            return httpx.Response(
                503, headers={"x-schema-version": "3.0", "retry-after": "3"}, json={"error": "DEGRADED"}
            )
        return httpx.Response(202, headers={"x-schema-version": "3.0"}, json={"intake_id": 1, "state": "ACCEPTED"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with OperatorBridgeClient(_cfg(), client=client, sleep_fn=waits.append) as bridge:
        out = bridge.intake(
            source="other",
            url="https://example.invalid/jobs/9",
            title="Test Role",
            employer="Example",
            observed_at=NOW,
        )
    assert out["intake_id"] == 1
    assert calls == 3
    assert len(set(keys)) == 1 and len(keys[0]) >= 8  # exact same Idempotency-Key reused
    assert waits == [2.0, 3.0]


@pytest.mark.parametrize(
    ("status", "hdrs", "body", "exc_type", "expected_code"),
    [
        (
            401,
            {"x-schema-version": "3.0"},
            {"error": "TOKEN_INVALID_OR_EXPIRED"},
            BridgeAuthError,
            "TOKEN_INVALID_OR_EXPIRED",
        ),
        (401, {}, {"msg": "Invalid JWT"}, BridgeAuthError, "VERIFY_JWT_IS_ON"),
        (403, {"x-schema-version": "3.0"}, {"error": "SCOPE_MISSING"}, BridgeScopeError, "SCOPE_MISSING"),
        (403, {"x-schema-version": "3.0"}, {"error": "MODE_MISMATCH"}, BridgeModeMismatchError, "MODE_MISMATCH"),
        (403, {"x-schema-version": "3.0"}, {"error": "STOPPED"}, BridgeStoppedError, "STOPPED"),
        (409, {"x-schema-version": "3.0"}, {"error": "LEASE_HELD"}, BridgeConflictError, "LEASE_HELD"),
        (422, {"x-schema-version": "3.0"}, {"error": "BAD_URL"}, BridgeValidationError, "BAD_URL"),
        (429, {"x-schema-version": "3.0"}, {"error": "RATE_LIMIT"}, BridgeRateLimitError, "RATE_LIMIT"),
        (503, {"x-schema-version": "3.0"}, {"error": "DEGRADED"}, BridgeDegradedError, "DEGRADED"),
    ],
)
def test_bridge_error_mapping_and_no_retry_on_4xx(status, hdrs, body, exc_type, expected_code):
    count = 0

    def handler(_req: httpx.Request) -> httpx.Response:
        nonlocal count
        count += 1
        return httpx.Response(status, headers=hdrs, json=body)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with OperatorBridgeClient(_cfg(), client=client, sleep_fn=lambda _: None) as bridge:
        with pytest.raises(exc_type) as info:
            bridge.status()
    assert info.value.code == expected_code
    if status in {429, 503}:
        assert count == 3
    else:
        assert count == 1  # never retry 4xx


def test_download_pack_file_rejects_hash_mismatch():
    bad_file = PackFile(
        kind="cv_pdf",
        name="Example_CV.pdf",
        sha256="f" * 64,
        url="https://example.supabase.co/storage/v1/object/sign/aky-private/jobs/1/v1/cv.pdf?token=t",
    )
    client = httpx.Client(transport=httpx.MockTransport(lambda _r: httpx.Response(200, content=b"%PDF-1.4\n%%EOF\n")))
    with OperatorBridgeClient(_cfg(), client=client) as bridge:
        with pytest.raises(BridgeValidationError) as info:
            bridge.download_pack_file(bad_file)
    assert info.value.code == "SHA256_MISMATCH"


@pytest.mark.requires_postgres
def test_operator_bridge_client_against_real_deno_edge_function(conn, settings, tmp_path, allow_loopback_httpx):
    """End-to-end verification of OperatorBridgeClient against the real Deno Bridge Edge Function + PG 17."""
    deno = shutil.which("deno")
    if not deno:
        if os.environ.get("CI"):
            pytest.fail("deno is required in CI")
        pytest.skip("deno not installed")

    demo.collect(conn)
    classify.run(conn)
    tailor.run(conn, settings)
    submit.run(conn, settings)
    scoped_token = db.scalar(conn, "select issue_token('cloud-ro', '{read,intake}', 1)")
    full_token = db.scalar(conn, "select issue_token('cloud-op', '{read,intake,claim,write_jd,pack,result}', 1)")
    conn.commit()

    class FakeStorage(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers["content-length"])
            self.rfile.read(length)
            self.send_response(200)
            self.end_headers()
            payload = {"signedURL": self.path.removeprefix("/storage/v1") + "?token=t"}
            self.wfile.write(json.dumps(payload).encode())

        def log_message(self, *a):
            pass

    storage_srv = HTTPServer(("127.0.0.1", 0), FakeStorage)
    threading.Thread(target=storage_srv.serve_forever, daemon=True).start()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

    env = {
        **os.environ,
        "PORT": str(port),
        "SUPABASE_DB_URL": settings.database_url,
        "SUPABASE_SECRET_KEYS": '{"default": "sb_secret_x"}',
        "SUPABASE_URL": f"http://127.0.0.1:{storage_srv.server_port}",
    }
    log_path = tmp_path / "deno_bridge.log"
    log_fh = log_path.open("w+", encoding="utf-8")
    proc = subprocess.Popen(
        [
            deno,
            "run",
            "--quiet",
            "--no-lock",
            "--allow-net",
            "--allow-env",
            str(ROOT / "supabase/functions/bridge/index.ts"),
        ],
        env=env,
        stdout=log_fh,
        stderr=log_fh,
    )
    bridge_url = f"http://127.0.0.1:{port}/bridge"
    try:
        ro_cfg = _cfg(url=bridge_url, token=scoped_token, operator_id="cloud-ro", allow_loopback=True)
        for _ in range(150):
            try:
                with OperatorBridgeClient(ro_cfg) as ro_client:
                    ro_doc = ro_client.doctor()
                    break
            except BridgeDegradedError:
                assert proc.poll() is None, log_path.read_text()
                time.sleep(0.2)
        else:
            pytest.fail("Deno bridge did not become ready")

        # 1. Limited DRY_RUN token (read + intake) passes doctor/queue/status/intake and gets 403 SCOPE_MISSING on claim.
        assert ro_doc["mode"] == "DRY_RUN" and set(ro_doc["scopes"]) == {"read", "intake"}
        with OperatorBridgeClient(ro_cfg) as ro_client:
            page = ro_client.queue(limit=2)
            assert len(page["items"]) == 2
            st = ro_client.status()
            assert st["mode"] == "DRY_RUN"
            intake_res = ro_client.intake(
                source="company_site",
                url="https://example.invalid/jobs/cloud-test",
                title="Contracts Manager",
                employer="Demo Construction",
                observed_at=NOW,
            )
            assert intake_res["state"] == "ACCEPTED"
            with pytest.raises(BridgeScopeError):
                ro_client.claim(page["items"][0]["job_id"], page["items"][0]["revision"])

        # 2. Full DRY_RUN token verifies claim -> heartbeat -> pack -> result -> release.
        full_cfg = _cfg(url=bridge_url, token=full_token, operator_id="cloud-op", allow_loopback=True)
        with OperatorBridgeClient(full_cfg) as full_client:
            first, second = page["items"][0], page["items"][1]
            lease = full_client.claim(first["job_id"], first["revision"])
            hb = full_client.heartbeat(first["job_id"], lease.lease_id, lease.fencing_token)
            assert hb["lease_id"] == lease.lease_id
            pack = full_client.fetch_pack(first["job_id"], lease.lease_id, lease.fencing_token, first["revision"])
            assert pack.master == "V18" and len(pack.files) >= 2
            done = full_client.report_result(
                first["job_id"],
                lease.lease_id,
                lease.fencing_token,
                first["revision"],
                outcome="APPLIED_CONFIRMED",
                observed_at=NOW,
                receipt={"id": "SIM-CLOUD-01", "kind": "SIMULATED"},
            )
            assert done["status"] == "APPLIED_CONFIRMED"

            lease2 = full_client.claim(second["job_id"], second["revision"])
            rel = full_client.release(
                second["job_id"], lease2.lease_id, lease2.fencing_token, reason="STOPPED_BEFORE_SUBMIT"
            )
            assert rel["state"] == "RELEASED"

            # 3. Revoked token immediately fails with 401 TOKEN_INVALID_OR_EXPIRED.
            db.scalar(conn, "select revoke_tokens('cloud-op')")
            conn.commit()
            with pytest.raises(BridgeAuthError) as auth_err:
                full_client.doctor()
            assert auth_err.value.code == "TOKEN_INVALID_OR_EXPIRED"
    finally:
        proc.terminate()
        proc.wait(10)
        log_fh.close()
        storage_srv.shutdown()
