"""Synthetic portal E2E, cross-platform locking, temp-file cleanup, and CLI tests."""

from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path
from typing import IO

import httpx
import pytest

from operators import cli as op_cli
from operators.core.config import OperatorMode
from operators.core.locking import (
    CrossPlatformLock,
    LockAcquisitionError,
    default_lock_backend,
    operator_process_lock,
)
from operators.core.pdf_upload import generate_synthetic_v18_sized_pdf, prepare_in_memory_pdf
from operators.core.synthetic_portal import CONFIRMATION_PHRASE, SyntheticPortalServer, SyntheticPortalSubmitter
from operators.core.tempfiles import SecureTempWorkspace
from operators.core.workflow import PortalSubmissionRequest


class _SimulatedWindowsBackend:
    """Deterministic in-process lock backend simulating msvcrt exclusive locking on any OS."""

    name = "windows-msvcrt-sim"

    def __init__(self) -> None:
        self._held: set[str] = set()

    def try_lock(self, fh: IO[bytes]) -> bool:
        key = str(Path(fh.name).resolve())
        if key in self._held:
            return False
        self._held.add(key)
        return True

    def unlock(self, fh: IO[bytes]) -> None:
        self._held.discard(str(Path(fh.name).resolve()))


def test_cross_platform_lock_native_and_simulated_windows(tmp_path):
    assert default_lock_backend("linux").name == "posix-fcntl"
    assert default_lock_backend("darwin").name == "posix-fcntl"
    assert default_lock_backend("win32").name == "windows-msvcrt"

    # Native OS lock (fcntl on Linux CI, msvcrt on Windows CI)
    lock_file = tmp_path / "native.lock"
    first = CrossPlatformLock(lock_file)
    second = CrossPlatformLock(lock_file)
    with first:
        assert first.is_locked
        with pytest.raises(LockAcquisitionError, match="LOCK_BUSY"):
            second.acquire()
    assert not first.is_locked
    with second:
        assert second.is_locked

    # Simulated Windows backend contention test (runs on Linux as well)
    sim = _SimulatedWindowsBackend()
    with operator_process_lock(tmp_path, "win-op", backend=sim):
        with pytest.raises(LockAcquisitionError, match="LOCK_BUSY"):
            with operator_process_lock(tmp_path, "win-op", backend=sim):
                pass


def test_secure_temp_workspace_permissions_and_guaranteed_cleanup(tmp_path):
    created_root: Path | None = None
    created_file: Path | None = None

    with pytest.raises(RuntimeError, match="simulated failure"):
        with SecureTempWorkspace(prefix="aky-test-", base_dir=tmp_path) as ws:
            created_root = ws.root
            created_file = ws.write_bytes("temp_pack.bin", b"synthetic-bytes-12345")
            assert created_file.is_file()
            if not sys.platform.startswith("win"):
                mode = stat.S_IMODE(os.stat(created_root).st_mode)
                assert mode == 0o700
            with pytest.raises(ValueError, match="Unsafe temporary filename"):
                ws.write_bytes("../escape.bin", b"x")
            raise RuntimeError("simulated failure")

    assert created_file is not None and not created_file.exists()
    assert created_root is not None and not created_root.exists()


def test_synthetic_portal_e2e_buffer_pdf_gate_receipt_and_duplicate_block(allow_loopback_httpx):
    v18_sized_pdf = generate_synthetic_v18_sized_pdf(pages=3, target_min_bytes=70_000)
    payload = prepare_in_memory_pdf("v18_equivalent_synthetic.pdf", v18_sized_pdf)

    with SyntheticPortalServer() as portal:
        session = portal.state.create_session(ttl_seconds=600)
        headers = {"X-Session-Token": session}

        # 1. Confirm gate blocks unapproved attempts.
        with httpx.Client(timeout=10.0) as client:
            submitter_unapproved = SyntheticPortalSubmitter(portal.base_url, approve_gate=False, client=client)
            pending = submitter_unapproved.submit(
                PortalSubmissionRequest(
                    job_id=501,
                    application_id=10,
                    platform="synthetic_portal",
                    apply_url=f"{portal.base_url}/api/jobs",
                    mode=OperatorMode.DRY_RUN,
                    cv_pdf=payload,
                    cover_letter_pdf=None,
                    auth_headers=headers,
                )
            )
            assert pending.outcome == "WAITING_USER"
            assert pending.pdf_sha256_echo == payload.sha256
            draft_id = next(iter(portal.state.drafts))
            bad_gate = client.post(
                f"{portal.base_url}/api/confirm/{draft_id}",
                json={"gate_approved": False, "confirm_phrase": "WRONG"},
                headers=headers,
            )
            assert bad_gate.status_code == 400 and bad_gate.json()["error"] == "CONFIRMATION_GATE_REQUIRED"

            # 2. Approved confirmation gate succeeds and produces SIM- receipt with exact SHA-256.
            ok_gate = client.post(
                f"{portal.base_url}/api/confirm/{draft_id}",
                json={"gate_approved": True, "confirm_phrase": CONFIRMATION_PHRASE},
                headers=headers,
            )
            assert ok_gate.status_code == 200
            rcpt = ok_gate.json()
            assert rcpt["receipt_id"].startswith("SIM-")
            assert rcpt["real_application_sent"] is False
            assert rcpt["real_email_sent"] is False
            assert rcpt["pdf_sha256"] == payload.sha256
            assert rcpt["pdf_bytes"] == payload.size_bytes

            # 3. Duplicate submission to same job is blocked by 409 DUPLICATE_APPLICATION.
            dup_submitter = SyntheticPortalSubmitter(portal.base_url, approve_gate=True, client=client)
            dup = dup_submitter.submit(
                PortalSubmissionRequest(
                    job_id=501,
                    application_id=10,
                    platform="synthetic_portal",
                    apply_url=f"{portal.base_url}/api/jobs",
                    mode=OperatorMode.DRY_RUN,
                    cv_pdf=payload,
                    cover_letter_pdf=None,
                    auth_headers=headers,
                )
            )
            assert dup.http_status == 409 and "DUPLICATE_APPLICATION" in dup.body_text

            # 4. Expired session returns 401 AUTH_REQUIRED.
            portal.state.expire_session(session)
            expired = dup_submitter.submit(
                PortalSubmissionRequest(
                    job_id=502,
                    application_id=11,
                    platform="synthetic_portal",
                    apply_url=f"{portal.base_url}/api/jobs",
                    mode=OperatorMode.DRY_RUN,
                    cv_pdf=payload,
                    cover_letter_pdf=None,
                    auth_headers=headers,
                )
            )
            assert expired.outcome == "AUTH_REQUIRED" and expired.http_status == 401


def test_cli_synthetic_selftest_and_auth_check(capsys, allow_loopback_httpx):
    assert op_cli.main(["--runtime", "cloud", "--mode", "DRY_RUN", "synthetic-selftest"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "PASS"
    assert out["pdf_sha256_matched"] is True
    assert out["pdf_size_bytes"] >= 65_536
    assert out["real_application_sent"] is False
    assert out["receipt"]["id"].startswith("SIM-")

    assert op_cli.main(["--runtime", "local", "auth-check", "--platform", "linkedin"]) == 0
    auth_out = json.loads(capsys.readouterr().out)
    assert auth_out["status"] == "MANUAL_HANDOFF"
