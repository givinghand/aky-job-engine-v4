"""Workflow safety tests: DRY_RUN/LIVE isolation, duplicate prevention, and platform fault isolation."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from operators.cloud.runner import CloudExecutor
from operators.core.auth import (
    AuthRegistry,
    OAuth2TokenAdapter,
    OAuth2TokenState,
    SessionCredentialState,
    SessionTokenAdapter,
)
from operators.core.bridge_client import BridgeValidationError, OperatorBridgeClient
from operators.core.config import OperatorConfig, OperatorMode, RuntimeTarget
from operators.core.pdf_upload import generate_synthetic_v18_sized_pdf
from operators.core.synthetic_portal import SyntheticPortalSubmitter
from operators.core.workflow import (
    DuplicateApplicationGuard,
    PortalSubmissionRequest,
    PortalSubmissionResponse,
)
from operators.local.runner import LocalExecutor

SYNTHETIC_TOKEN = "aky_" + ("0" * 64)
NOW = "2026-12-31T12:00:00Z"


def _make_mock_bridge_transport(queue_items: list[dict], pdf_bytes: bytes, *, server_mode: str = "DRY_RUN"):
    pdf_hash = hashlib.sha256(pdf_bytes).hexdigest()
    recorded_results: list[dict] = []
    recorded_releases: list[dict] = []
    claimed_jobs: set[int] = set()

    def handler(request: httpx.Request) -> httpx.Response:
        hdr = {"x-schema-version": "3.0"}
        path = request.url.path
        body = json.loads(request.content.decode()) if request.content else {}

        if path.endswith("/v3/doctor"):
            return httpx.Response(
                200,
                headers=hdr,
                json={
                    "mode": server_mode,
                    "schema_version": "3.0",
                    "stopped": False,
                    "server_time": NOW,
                    "operator_id": "cloud-op",
                    "scopes": ["read", "intake", "claim", "write_jd", "pack", "result"],
                    "token_expires_at": "2027-01-01T00:00:00Z",
                },
            )
        if path.endswith("/v3/queue"):
            return httpx.Response(200, headers=hdr, json={"items": queue_items, "next_cursor": None})
        if path.endswith("/claim"):
            job_id = int(path.split("/")[-2])
            if job_id in claimed_jobs:
                return httpx.Response(409, headers=hdr, json={"error": "LEASE_HELD"})
            claimed_jobs.add(job_id)
            return httpx.Response(
                200,
                headers=hdr,
                json={
                    "job_id": job_id,
                    "application_id": job_id * 10,
                    "lease_id": f"00000000-0000-4000-8000-{job_id:012d}",
                    "expires_at": "2027-01-01T00:15:00Z",
                    "fencing_token": job_id,
                    "revision": 1,
                    "work": "READY_TO_APPLY",
                },
            )
        if path.endswith("/pack"):
            job_id = int(path.split("/")[-2])
            item = next(i for i in queue_items if i["job_id"] == job_id)
            return httpx.Response(
                200,
                headers=hdr,
                json={
                    "job_id": job_id,
                    "application_id": job_id * 10,
                    "revision": 1,
                    "apply_url": item["url"],
                    "cv_version": 1,
                    "master": "V18",
                    "content_hash": pdf_hash,
                    "expires_at": "2027-01-01T00:05:00Z",
                    "files": [
                        {
                            "kind": "cv_pdf",
                            "name": "Example_V18.pdf",
                            "sha256": pdf_hash,
                            "url": f"https://example.supabase.co/storage/v1/object/sign/aky-private/jobs/{job_id}/v1/cv.pdf?token=t",
                        }
                    ],
                },
            )
        if "/storage/v1/object/sign/" in path:
            return httpx.Response(200, content=pdf_bytes)
        if path.endswith("/result"):
            recorded_results.append(body)
            return httpx.Response(
                200, headers=hdr, json={"job_id": body.get("job_id", 0), "application_id": 1, "status": body["outcome"]}
            )
        if path.endswith("/release"):
            recorded_releases.append(body)
            return httpx.Response(200, headers=hdr, json={"job_id": 0, "state": "RELEASED"})
        return httpx.Response(404, headers=hdr, json={"error": "UNKNOWN_PATH"})

    return httpx.MockTransport(handler), recorded_results, recorded_releases


def test_dry_run_and_live_receipt_isolation_guards():
    dry_cfg = OperatorConfig(
        bridge_url="https://example.supabase.co/functions/v1/bridge",
        bridge_token=SYNTHETIC_TOKEN,
        mode=OperatorMode.DRY_RUN,
    )
    live_cfg = OperatorConfig(
        bridge_url="https://example.supabase.co/functions/v1/bridge",
        bridge_token=SYNTHETIC_TOKEN,
        mode=OperatorMode.LIVE,
    )
    noop_client = httpx.Client(transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={})))

    with OperatorBridgeClient(dry_cfg, client=noop_client) as dry_bridge:
        with pytest.raises(BridgeValidationError, match="DRY_RUN"):
            dry_bridge.report_result(
                1,
                "11111111-1111-4111-8111-111111111111",
                1,
                1,
                outcome="APPLIED_CONFIRMED",
                observed_at=NOW,
                receipt={"id": "REAL-999", "kind": "PORTAL_ID"},
            )

    with OperatorBridgeClient(live_cfg, client=noop_client) as live_bridge:
        with pytest.raises(BridgeValidationError, match="LIVE"):
            live_bridge.report_result(
                1,
                "11111111-1111-4111-8111-111111111111",
                1,
                1,
                outcome="APPLIED_CONFIRMED",
                observed_at=NOW,
                receipt={"id": "SIM-999", "kind": "SIMULATED"},
            )
        with pytest.raises(BridgeValidationError, match="user_confirmed"):
            live_bridge.report_result(
                1,
                "11111111-1111-4111-8111-111111111111",
                1,
                1,
                outcome="APPLIED_CONFIRMED",
                observed_at=NOW,
                receipt={"id": "MANUAL-1", "kind": "USER_CONFIRMED", "user_confirmed": False},
            )

    # Synthetic submitter refuses LIVE mode.
    sub = SyntheticPortalSubmitter("http://127.0.0.1:1")
    with pytest.raises(RuntimeError, match="DRY_RUN"):
        sub.submit(
            PortalSubmissionRequest(
                job_id=1,
                application_id=1,
                platform="synthetic_portal",
                apply_url="http://127.0.0.1:1",
                mode=OperatorMode.LIVE,
                cv_pdf=None,  # type: ignore[arg-type]
                cover_letter_pdf=None,
            )
        )


def test_cloud_executor_isolates_auth_and_captcha_failures_while_continuing_other_platforms():
    pdf_bytes = generate_synthetic_v18_sized_pdf(pages=2, target_min_bytes=16_384)
    queue_items = [
        {
            "job_id": 1,
            "title": "Role L",
            "company": "C1",
            "url": "https://www.linkedin.com/jobs/view/1",
            "location": "TR",
            "status": "READY_TO_APPLY",
            "score": 90,
            "revision": 1,
        },
        {
            "job_id": 2,
            "title": "Role C",
            "company": "C2",
            "url": "https://captcha-portal.example.invalid/jobs/2",
            "location": "TR",
            "status": "READY_TO_APPLY",
            "score": 88,
            "revision": 1,
        },
        {
            "job_id": 3,
            "title": "Role C2",
            "company": "C2",
            "url": "https://captcha-portal.example.invalid/jobs/3",
            "location": "TR",
            "status": "READY_TO_APPLY",
            "score": 87,
            "revision": 1,
        },
        {
            "job_id": 4,
            "title": "Role OK",
            "company": "C3",
            "url": "https://healthy-portal.example.invalid/jobs/4",
            "location": "TR",
            "status": "READY_TO_APPLY",
            "score": 85,
            "revision": 1,
        },
    ]
    transport, results, releases = _make_mock_bridge_transport(queue_items, pdf_bytes)
    now = datetime.now(UTC)
    auth = AuthRegistry()
    auth.register(
        OAuth2TokenAdapter(
            "captcha-portal.example.invalid",
            token_state=OAuth2TokenState(access_token="ok-1", expires_at=now + timedelta(hours=1)),
        )
    )
    auth.register(
        SessionTokenAdapter(
            "healthy-portal.example.invalid",
            state=SessionCredentialState(session_token="ok-2", expires_at=now + timedelta(hours=1)),
        )
    )

    class MixedSubmitter:
        def submit(self, req: PortalSubmissionRequest) -> PortalSubmissionResponse:
            if req.platform == "captcha-portal.example.invalid":
                return PortalSubmissionResponse(
                    outcome="GATE_BLOCKED",
                    http_status=403,
                    body_text="Cloudflare Turnstile reCAPTCHA challenge",
                    submitted_attempt_started=False,
                )
            return PortalSubmissionResponse(
                outcome="APPLIED_CONFIRMED",
                receipt={"id": f"SIM-{req.job_id}", "kind": "SIMULATED"},
                http_status=200,
                body_text="OK",
                submitted_attempt_started=True,
                pdf_sha256_echo=req.cv_pdf.sha256,
            )

    cfg = OperatorConfig(
        bridge_url="https://example.supabase.co/functions/v1/bridge",
        bridge_token=SYNTHETIC_TOKEN,
        operator_id="cloud-op",
        mode=OperatorMode.DRY_RUN,
        runtime=RuntimeTarget.CLOUD,
    )
    executor = CloudExecutor(
        config=cfg, auth=auth, submitter=MixedSubmitter(), http_client=httpx.Client(transport=transport)
    )
    summary = executor.run_once()

    assert summary.manual_handoffs == 1  # LinkedIn -> MANUAL_HANDOFF (never claimed)
    assert summary.confirmed == 1  # Job 4 on healthy-portal succeeded despite captcha-portal halting!
    assert "captcha-portal.example.invalid" in summary.halted_platforms
    assert len(auth.owner_notices) == 1  # single deduplicated notice for captcha-portal
    assert (
        len(releases) == 1 and releases[0]["reason"] == "STOPPED_BEFORE_SUBMIT"
    )  # Job 2 released cleanly; Job 3 skipped before claim!
    assert len(results) == 1 and results[0]["receipt"]["id"] == "SIM-4"


def test_local_executor_duplicate_application_prevention(tmp_path):
    pdf_bytes = generate_synthetic_v18_sized_pdf(pages=1, target_min_bytes=4096)
    queue_items = [
        {
            "job_id": 77,
            "title": "Role 77",
            "company": "C77",
            "url": "https://healthy.example.invalid/jobs/77",
            "location": "TR",
            "status": "READY_TO_APPLY",
            "score": 90,
            "revision": 1,
        },
    ]
    transport, results, _releases = _make_mock_bridge_transport(queue_items, pdf_bytes)
    now = datetime.now(UTC)
    auth = AuthRegistry()
    auth.register(
        SessionTokenAdapter(
            "healthy.example.invalid",
            state=SessionCredentialState(session_token="ok", expires_at=now + timedelta(hours=1)),
        )
    )

    class OkSubmitter:
        def submit(self, req: PortalSubmissionRequest) -> PortalSubmissionResponse:
            return PortalSubmissionResponse(
                outcome="APPLIED_CONFIRMED",
                receipt={"id": "SIM-77", "kind": "SIMULATED"},
                submitted_attempt_started=True,
                pdf_sha256_echo=req.cv_pdf.sha256,
            )

    cfg = OperatorConfig(
        bridge_url="https://example.supabase.co/functions/v1/bridge",
        bridge_token=SYNTHETIC_TOKEN,
        operator_id="local-op",
        mode=OperatorMode.DRY_RUN,
        runtime=RuntimeTarget.LOCAL,
        lock_dir=tmp_path,
    )
    guard = DuplicateApplicationGuard()
    local_exec = LocalExecutor(
        config=cfg, auth=auth, submitter=OkSubmitter(), http_client=httpx.Client(transport=transport)
    )
    first = local_exec.run_once(duplicate_guard=guard)
    second = local_exec.run_once(duplicate_guard=guard)

    assert first.confirmed == 1
    assert second.confirmed == 0
    assert any(r.code == "DUPLICATE_PREVENTED" for r in second.records)
    assert len(results) == 1
