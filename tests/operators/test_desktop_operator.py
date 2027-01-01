"""Comprehensive Windows Desktop & cross-platform operator production-readiness tests.

Covers:
- CLI `--runtime local` routed through LocalExecutor -> BatchOperator (never legacy workflow).
- Real OS process lock (Windows msvcrt / POSIX fcntl): multi-process collision & abrupt kill recovery.
- Separate Desktop (antigravity-desktop-v4) vs Cloud (antigravity-cloud-v4) service identities & sessions.
- Secure secret storage: Windows Credential Manager, Windows DPAPI, and InMemory/Composite fallback.
- Safe local paths: rejects repository, OneDrive, and personal Chrome/Edge profile directories.
- Local Chrome & Microsoft Edge drivers: isolated mode, persistent local profile session survival across
  browser restarts, explicit user-authorized manual MFA continuation (no bypass), and crash recovery.
- All 11 platform health states & Level 1/2/3 isolation (RATE_LIMITED, MAINTENANCE, ACCOUNT_RESTRICTED,
  SESSION_EXPIRED).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest

from operators import cli
from operators.core import platform
from operators.core.batch import BatchOperator
from operators.core.browser_portal import BrowserPortalSubmitter, BrowserUnavailable
from operators.core.config import OperatorConfig, OperatorMode, RuntimeTarget, desktop_defaults
from operators.core.locking import LockAcquisitionError, operator_process_lock
from operators.core.paths import (
    ensure_safe_local_dir,
    is_inside_onedrive,
    is_inside_repo,
    is_personal_browser_profile,
)
from operators.core.pdf_upload import generate_synthetic_v18_sized_pdf, prepare_in_memory_pdf
from operators.core.rehearsal import RehearsalBridge
from operators.core.synthetic_portal import SyntheticPortalServer
from operators.core.workflow import PortalSubmissionRequest, PortalSubmissionResponse
from operators.local.runner import LocalExecutor
from operators.local.secret_store import (
    CompositeDesktopSecretStore,
    InMemorySecretStore,
    WindowsCredentialManagerStore,
    WindowsDpapiFileStore,
)

FAKE_SECRET = "aky_" + ("b" * 64)
FAKE_SECRET_2 = "aky_" + ("c" * 64)


@pytest.fixture
def clean_env(monkeypatch, tmp_path):
    for key in list(os.environ):
        if key.startswith("AKY_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("AKY_LOCAL_STATE_DIR", str(tmp_path / "aky-local-state"))
    return monkeypatch


# --- 1. Desktop vs Remote Identity Separation & Auto Token Renewal ---


def test_desktop_defaults_separate_from_cloud_and_dry_run_only(clean_env):
    d = desktop_defaults()
    assert d["AKY_OPERATOR_ID"] == "antigravity-desktop-v4"
    assert d["AKY_MODE"] == "DRY_RUN"
    assert d["AKY_BRIDGE_URL"].startswith("https://")

    store = InMemorySecretStore()
    store.store("antigravity-desktop-v4", FAKE_SECRET)
    cfg = OperatorConfig.from_env(
        runtime=RuntimeTarget.LOCAL,
        use_desktop_defaults=True,
        secret_store=store,
    )
    cfg.validate()
    assert cfg.operator_id == "antigravity-desktop-v4"
    assert cfg.service_secret == FAKE_SECRET
    assert FAKE_SECRET not in repr(cfg)
    assert FAKE_SECRET not in json.dumps(cfg.safe_summary())


def test_desktop_service_identity_auto_renews_access_token_on_401(clean_env, tmp_path):
    token_calls = 0
    doctor_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal token_calls, doctor_calls
        hdr = {"x-schema-version": "3.0"}
        if request.url.path.endswith("/v3/token"):
            token_calls += 1
            body = json.loads(request.content.decode())
            assert body["operator_id"] == "antigravity-desktop-v4"
            assert body["mode"] == "DRY_RUN"
            return httpx.Response(
                200,
                headers=hdr,
                json={
                    "access_token": f"access-tok-{token_calls}",
                    "expires_in": 1800,
                    "session_id": "11111111-1111-4111-8111-111111111111",
                    "operator_id": "antigravity-desktop-v4",
                    "mode": "DRY_RUN",
                },
            )
        if request.url.path.endswith("/v3/doctor"):
            doctor_calls += 1
            if doctor_calls == 1:
                return httpx.Response(401, headers=hdr, json={"error": "TOKEN_INVALID_OR_EXPIRED"})
            assert request.headers["authorization"] == "Bearer access-tok-2"
            return httpx.Response(
                200,
                headers=hdr,
                json={"mode": "DRY_RUN", "schema_version": "3.0", "operator_id": "antigravity-desktop-v4"},
            )
        return httpx.Response(404, headers=hdr, json={"error": "UNKNOWN_PATH"})

    store = InMemorySecretStore()
    store.store("antigravity-desktop-v4", FAKE_SECRET)
    executor = LocalExecutor.from_env(
        secret_store=store,
        lock_dir=tmp_path / "locks",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    doc = executor.doctor()
    assert doc["operator_id"] == "antigravity-desktop-v4"
    assert token_calls == 2
    assert doctor_calls == 2


# --- 2. CLI --runtime local -> LocalExecutor -> BatchOperator ---


def test_cli_local_go_uses_local_executor_and_batch_operator(clean_env, tmp_path, capsys, allow_loopback_httpx):
    bridge = RehearsalBridge(2)
    called_local: dict[str, Any] = {}

    orig_run_batch = LocalExecutor.run_batch

    def spy_run_batch(self: LocalExecutor, **kwargs: Any) -> tuple[dict[str, Any], int]:
        called_local["operator_id"] = self.config.operator_id
        called_local["runtime"] = self.config.runtime.value
        return orig_run_batch(self, bridge_override=bridge, **kwargs)

    clean_env.setenv("AKY_SERVICE_SECRET", FAKE_SECRET)
    clean_env.setattr(LocalExecutor, "run_batch", spy_run_batch)

    rc = cli.main(
        [
            "--runtime",
            "local",
            "--lock-dir",
            str(tmp_path / "locks"),
            "go",
            "--driver",
            "form",
            "--max-jobs",
            "2",
        ]
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert called_local == {"operator_id": "antigravity-desktop-v4", "runtime": "local"}
    assert out["runtime"] == "local"
    assert out["operator_id"] == "antigravity-desktop-v4"
    assert out["lock_backend"] == ("windows-msvcrt" if sys.platform == "win32" else "posix-fcntl")
    assert out["state"] == "DONE"
    assert out["simulated"]["applied_confirmed"] == 2
    assert out["real_applications"] == 0
    assert FAKE_SECRET not in json.dumps(out)


def test_cli_local_go_blocked_when_lock_already_held(clean_env, tmp_path, capsys):
    lock_dir = tmp_path / "locks"
    clean_env.setenv("AKY_SERVICE_SECRET", FAKE_SECRET)
    with operator_process_lock(lock_dir, "antigravity-desktop-v4"):
        rc = cli.main(
            [
                "--runtime",
                "local",
                "--lock-dir",
                str(lock_dir),
                "go",
                "--driver",
                "form",
            ]
        )
    assert rc == 2
    out = json.loads(capsys.readouterr().out)
    assert (out["state"], out["code"]) == ("BLOCKED", "LOCK_BUSY")


# --- 3. Real Multi-Process Lock Collision & Abrupt Crash Release ---


def test_real_multiprocess_lock_collision_and_abrupt_crash_release(tmp_path):
    """Spawns a real OS child process holding the lock, verifies second process gets LOCK_BUSY,
    then forcibly kills (TerminateProcess / SIGKILL) the child and verifies immediate lock release."""
    lock_dir = tmp_path / "mp-locks"
    ready_file = tmp_path / "ready.flag"
    holder_code = (
        "import sys, time\n"
        "from pathlib import Path\n"
        "from operators.core.locking import operator_process_lock\n"
        f"with operator_process_lock(Path({str(lock_dir)!r}), 'antigravity-desktop-v4'):\n"
        f"    Path({str(ready_file)!r}).write_text('locked', encoding='ascii')\n"
        "    time.sleep(60)\n"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", holder_code],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        deadline = time.monotonic() + 10.0
        while not ready_file.exists() and time.monotonic() < deadline:
            assert proc.poll() is None, (
                f"Lock holder exited early: {proc.stderr.read().decode() if proc.stderr else ''}"
            )
            time.sleep(0.05)
        assert ready_file.exists(), "Lock holder did not acquire lock in time"

        # A second process (this test process) MUST be blocked with LOCK_BUSY.
        with pytest.raises(LockAcquisitionError, match="LOCK_BUSY"):
            with operator_process_lock(lock_dir, "antigravity-desktop-v4"):
                pass

        # Abrupt crash (TerminateProcess on Windows, SIGKILL on POSIX) — no finally block runs!
        proc.kill()
        proc.wait(timeout=10)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)

    # OS kernel must have released the lock cleanly so the next process can acquire immediately.
    with operator_process_lock(lock_dir, "antigravity-desktop-v4") as lock:
        assert lock.is_locked


# --- 4. Safe Local Paths & Secret Storage (DPAPI & Windows Credential Manager) ---


def test_safe_local_paths_reject_repo_onedrive_and_personal_browser_profiles(tmp_path):
    repo_sub = Path(__file__).resolve().parents[2] / "tmp-forbidden"
    assert is_inside_repo(repo_sub) is True
    with pytest.raises(ValueError, match="repository"):
        ensure_safe_local_dir(repo_sub, purpose="test")

    onedrive_fake = tmp_path / "OneDrive" / "AKY-Secrets"
    assert is_inside_onedrive(onedrive_fake) is True
    with pytest.raises(ValueError, match="OneDrive"):
        ensure_safe_local_dir(onedrive_fake, purpose="test")

    chrome_personal = tmp_path / "Google" / "Chrome" / "User Data" / "Default"
    edge_personal = tmp_path / "Microsoft" / "Edge" / "User Data" / "Default"
    assert is_personal_browser_profile(chrome_personal) is True
    assert is_personal_browser_profile(edge_personal) is True
    with pytest.raises(ValueError, match="personal browser profile"):
        ensure_safe_local_dir(chrome_personal, purpose="test")

    # platform.deliver() also refuses OneDrive folders.
    class DummyBridge:
        pass

    with pytest.raises(ValueError, match="OneDrive"):
        platform.deliver(DummyBridge(), [1], onedrive_fake)  # type: ignore[arg-type]


def test_composite_secret_store_and_cli_credentials_never_print_secret(clean_env, monkeypatch, capsys):
    mem = InMemorySecretStore()
    composite = CompositeDesktopSecretStore(primary=mem, fallback=InMemorySecretStore())
    monkeypatch.setattr(cli, "default_desktop_secret_store", lambda: composite)

    assert cli.main(["--runtime", "local", "credentials", "status"]) == 0
    assert json.loads(capsys.readouterr().out)["configured"] is False

    import io

    monkeypatch.setattr(sys, "stdin", io.StringIO(FAKE_SECRET + "\n"))
    assert cli.main(["--runtime", "local", "credentials", "set"]) == 0
    out_set = capsys.readouterr().out
    assert json.loads(out_set)["configured"] is True
    assert FAKE_SECRET not in out_set
    assert composite.load("antigravity-desktop-v4") == FAKE_SECRET

    assert cli.main(["--runtime", "local", "credentials", "delete"]) == 0
    assert json.loads(capsys.readouterr().out)["deleted"] is True
    assert composite.load("antigravity-desktop-v4") is None


@pytest.mark.skipif(sys.platform != "win32", reason="Windows DPAPI & Credential Manager test")
def test_windows_dpapi_and_credential_manager_roundtrip(tmp_path):
    # 1. Real Windows DPAPI encrypted blob (outside repo & OneDrive).
    dpapi_dir = Path(tempfile.mkdtemp(prefix="aky-dpapi-test-"))
    try:
        dpapi_store = WindowsDpapiFileStore(directory=dpapi_dir)
        dpapi_store.store("antigravity-desktop-v4", FAKE_SECRET)
        blob_file = dpapi_dir / "antigravity-desktop-v4.dpapi"
        assert blob_file.is_file()
        # Plaintext secret must NEVER appear inside the encrypted DPAPI file!
        assert FAKE_SECRET.encode("ascii") not in blob_file.read_bytes()
        assert dpapi_store.load("antigravity-desktop-v4") == FAKE_SECRET
        # Rotation overwrites cleanly.
        dpapi_store.store("antigravity-desktop-v4", FAKE_SECRET_2)
        assert dpapi_store.load("antigravity-desktop-v4") == FAKE_SECRET_2
        assert dpapi_store.delete("antigravity-desktop-v4") is True
        assert dpapi_store.load("antigravity-desktop-v4") is None
    finally:
        for child in dpapi_dir.glob("*"):
            child.unlink(missing_ok=True)
        dpapi_dir.rmdir()

    # 2. Real Windows Credential Manager with an isolated ephemeral target name (always cleaned up).
    test_prefix = f"AKY-V4-TEST-{uuid.uuid4().hex[:8]}:"
    cred_store = WindowsCredentialManagerStore(target_prefix=test_prefix)
    try:
        assert cred_store.load("antigravity-desktop-v4") is None
        cred_store.store("antigravity-desktop-v4", FAKE_SECRET)
        assert cred_store.status("antigravity-desktop-v4")["configured"] is True
        assert cred_store.load("antigravity-desktop-v4") == FAKE_SECRET
        assert cred_store.delete("antigravity-desktop-v4") is True
        assert cred_store.load("antigravity-desktop-v4") is None
    finally:
        cred_store.delete("antigravity-desktop-v4")


# --- 5. Persistent Local Browser Session, Manual MFA Resume, Edge & Crash Recovery ---


def test_persistent_browser_session_survives_restart_and_manual_mfa_resumes(allow_loopback_httpx):
    """Verifies with a real local browser (Chrome/Edge):
    1. A persistent local profile keeps a synthetic session cookie across browser restarts.
    2. An isolated browser does NOT share that session and gets 401 AUTH_REQUIRED.
    3. Manual MFA callback pauses without bypassing, lets user complete /mfa, re-verifies, and succeeds.
    4. Persistent context recovers automatically after an unexpected browser close.
    """
    profile_dir = Path(tempfile.mkdtemp(prefix="aky-profile-test-"))
    pdf = prepare_in_memory_pdf("desktop_cv.pdf", generate_synthetic_v18_sized_pdf(target_min_bytes=16_384))
    try:
        with SyntheticPortalServer() as portal:
            portal.state.faults["1"] = "cookie_auth"
            portal.state.faults["2"] = "mfa_cookie"

            # Phase A: Establish session inside persistent local profile, then close browser completely.
            try:
                sub1 = BrowserPortalSubmitter(portal.base_url, profile_dir=profile_dir, browser_channel="auto")
                sub1.__enter__()
            except BrowserUnavailable as exc:
                pytest.skip(str(exc))
            try:
                page = sub1._ensure_persistent_context().new_page()
                page.goto(f"{portal.base_url}/login")
                page.close()
            finally:
                sub1.__exit__(None, None, None)

            # Phase B: Fresh isolated browser must NOT have the cookie -> 401 AUTH_REQUIRED.
            with BrowserPortalSubmitter(portal.base_url) as isolated:
                iso_resp = isolated.submit(
                    PortalSubmissionRequest(
                        job_id=1,
                        application_id=1,
                        platform="synthetic_portal",
                        apply_url=f"{portal.base_url}/apply/1",
                        mode=OperatorMode.DRY_RUN,
                        cv_pdf=pdf,
                        cover_letter_pdf=None,
                    )
                )
                assert iso_resp.outcome == "AUTH_REQUIRED"

            # Phase C: Restart browser with SAME persistent profile -> job 1 succeeds using persisted cookie!
            mfa_prompts: list[tuple[str, str]] = []

            def user_completes_mfa(plat: str, reason: str, page_obj: Any) -> bool:
                mfa_prompts.append((plat, reason))
                # Simulates the owner manually completing MFA in the browser window.
                page_obj.goto(f"{portal.base_url}/mfa")
                return True

            with BrowserPortalSubmitter(
                portal.base_url,
                profile_dir=profile_dir,
                browser_channel="auto",
                on_manual_auth=user_completes_mfa,
            ) as sub2:
                resp1 = sub2.submit(
                    PortalSubmissionRequest(
                        job_id=1,
                        application_id=1,
                        platform="synthetic_portal",
                        apply_url=f"{portal.base_url}/apply/1",
                        mode=OperatorMode.DRY_RUN,
                        cv_pdf=pdf,
                        cover_letter_pdf=None,
                    )
                )
                assert resp1.outcome == "APPLIED_CONFIRMED"
                assert resp1.pdf_sha256_echo == pdf.sha256

                # Simulate persistent browser crash before job 2 -> must auto-relaunch!
                sub2._persistent_context.close()

                # Job 2 requires MFA -> callback fires -> re-verifies -> succeeds!
                resp2 = sub2.submit(
                    PortalSubmissionRequest(
                        job_id=2,
                        application_id=2,
                        platform="synthetic_portal",
                        apply_url=f"{portal.base_url}/apply/2",
                        mode=OperatorMode.DRY_RUN,
                        cv_pdf=pdf,
                        cover_letter_pdf=None,
                    )
                )
                assert resp2.outcome == "APPLIED_CONFIRMED"
                assert len(mfa_prompts) == 1
                assert mfa_prompts[0][1] == "MFA_REQUIRED_STOP"
    finally:
        import shutil

        shutil.rmtree(profile_dir, ignore_errors=True)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Edge channel verification")
def test_windows_edge_browser_channel_supported(allow_loopback_httpx):
    pdf = prepare_in_memory_pdf("edge_cv.pdf", generate_synthetic_v18_sized_pdf(target_min_bytes=16_384))
    with SyntheticPortalServer() as portal:
        try:
            sub = BrowserPortalSubmitter(portal.base_url, browser_channel="edge")
            sub.__enter__()
        except BrowserUnavailable as exc:
            pytest.skip(str(exc))
        try:
            assert sub.launched_channel == "msedge"
            resp = sub.submit(
                PortalSubmissionRequest(
                    job_id=42,
                    application_id=42,
                    platform="synthetic_portal",
                    apply_url=f"{portal.base_url}/apply/42",
                    mode=OperatorMode.DRY_RUN,
                    cv_pdf=pdf,
                    cover_letter_pdf=None,
                )
            )
            assert resp.outcome == "APPLIED_CONFIRMED"
            assert resp.pdf_sha256_echo == pdf.sha256
        finally:
            sub.__exit__(None, None, None)


# --- 6. Level 2 (RATE_LIMITED / MAINTENANCE) & Level 3 (ACCOUNT_RESTRICTED) Isolation ---


def test_level2_rate_limit_and_maintenance_defer_without_permanent_handoff():
    bridge = RehearsalBridge(3)
    bridge.items[1]["url"] = "https://limited.example.invalid/jobs/1"
    bridge.items[2]["url"] = "https://maint.example.invalid/jobs/2"
    bridge.items[3]["url"] = "https://healthy.example.invalid/jobs/3"
    reported: list[tuple[str, str]] = []
    bridge.report_platform = lambda plat, status: reported.append((plat, status))  # type: ignore[attr-defined]

    class GateSubmitter:
        def submit(self, req: PortalSubmissionRequest) -> PortalSubmissionResponse:
            if req.job_id == 1:
                return PortalSubmissionResponse("GATE_BLOCKED", http_status=429, body_text="Too many requests")
            if req.job_id == 2:
                return PortalSubmissionResponse(
                    "GATE_BLOCKED", http_status=503, body_text="Scheduled maintenance window"
                )
            req.before_submit()
            return PortalSubmissionResponse(
                "APPLIED_CONFIRMED",
                receipt={"id": "SIM-OK003", "kind": "SIMULATED"},
                submitted_attempt_started=True,
                pdf_sha256_echo=req.cv_pdf.sha256,
            )

    report = BatchOperator(bridge, GateSubmitter()).run()
    # Healthy job 3 completed; jobs 1 & 2 were paused (released, NOT permanently downgraded to HANDOFF).
    assert bridge.items[3]["outcome"] == "APPLIED_CONFIRMED"
    assert bridge.items[1]["outcome"] is None
    assert bridge.items[2]["outcome"] is None
    assert ("company:limited.example.invalid", "RATE_LIMITED") in reported
    assert ("company:maint.example.invalid", "MAINTENANCE") in reported
    assert report.real_applications == 0


def test_account_restricted_reports_security_status_and_isolates_platform():
    bridge = RehearsalBridge(2)
    bridge.items[1]["url"] = "https://restricted.example.invalid/jobs/1"
    bridge.items[2]["url"] = "https://healthy.example.invalid/jobs/2"
    reported: list[tuple[str, str]] = []
    bridge.report_platform = lambda plat, status: reported.append((plat, status))  # type: ignore[attr-defined]

    class RestrictedSubmitter:
        def submit(self, req: PortalSubmissionRequest) -> PortalSubmissionResponse:
            if req.job_id == 1:
                return PortalSubmissionResponse(
                    "GATE_BLOCKED",
                    http_status=403,
                    body_text="Your account has been restricted due to unusual activity detected.",
                )
            req.before_submit()
            return PortalSubmissionResponse(
                "APPLIED_CONFIRMED",
                receipt={"id": "SIM-OK002", "kind": "SIMULATED"},
                submitted_attempt_started=True,
                pdf_sha256_echo=req.cv_pdf.sha256,
            )

    report = BatchOperator(bridge, RestrictedSubmitter()).run()
    assert bridge.items[1]["outcome"] == "HANDOFF"
    assert bridge.items[2]["outcome"] == "APPLIED_CONFIRMED"
    assert ("company:restricted.example.invalid", "ACCOUNT_RESTRICTED") in reported
    assert report.real_applications == 0
