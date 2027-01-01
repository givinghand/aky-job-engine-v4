"""Desktop / Local Workstation Executor for Windows and Linux.

Characteristics:
- Uses a dedicated service identity (``antigravity-desktop-v4`` by default, separate from ``antigravity-cloud-v4``).
- Loads secrets safely from Windows Credential Manager / DPAPI (or explicit env/dotenv in tests).
- Enforces single-instance local execution via ``CrossPlatformLock`` (``msvcrt`` on Windows, ``fcntl`` on POSIX)
  while preserving authoritative PostgreSQL Bridge leases and fencing tokens.
- Uses the unified ``BatchOperator``, shared V3 Bridge contract, platform health isolation, and multi-channel
  application ledger (never bypassing the shared contract).
- Supports isolated ephemeral browser contexts (default) and dedicated persistent local Chrome / Edge profiles
  strictly outside the repository, OneDrive, and personal browser profile directories.
"""

from __future__ import annotations

import signal
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from operators.core import platform
from operators.core.auth import AuthRegistry
from operators.core.batch import BatchBridge, BatchOperator, BatchReport
from operators.core.bridge_client import OperatorBridgeClient
from operators.core.channel import apply_on_channel, from_records
from operators.core.config import OperatorConfig, OperatorMode, RuntimeTarget
from operators.core.locking import LockBackend, operator_process_lock
from operators.core.rehearsal import open_driver
from operators.core.synthetic_portal import SyntheticPortalServer
from operators.core.tempfiles import SecureTempWorkspace
from operators.core.workflow import (
    DuplicateApplicationGuard,
    OperatorWorkflow,
    PortalSubmitter,
    WorkflowSummary,
)
from operators.local.paths import (
    default_desktop_browser_profile_dir,
    default_desktop_lock_dir,
    default_desktop_packages_dir,
    default_desktop_postings_dir,
    default_desktop_session_file,
    ensure_safe_local_dir,
)
from operators.local.secret_store import DesktopSecretStore

NEXT = {
    "DONE": "Finished. Nothing is left that this operator may do.",
    "PAUSED": "Work is left. Run the same command again; it goes on where it stopped.",
    "BLOCKED": "Stopped by a switch or a permission. Do not retry. Report the code to the owner.",
    "ERROR": "The bridge did not answer as expected. Run the same command once more; if the code comes back, report it.",
}
EXIT = {"DONE": 0, "PAUSED": 3, "BLOCKED": 2, "ERROR": 1}


@dataclass
class LocalExecutor:
    """Cross-platform local workstation executor (Windows Desktop primary, Linux compatible)."""

    config: OperatorConfig
    auth: AuthRegistry
    submitter: PortalSubmitter | None = None
    http_client: httpx.Client | None = None
    lock_backend: LockBackend | None = None
    browser_channel: str = "auto"
    browser_profile: Path | None = None
    headless: bool = True
    on_manual_auth: Callable[[str, str, Any], bool] | None = None

    def __post_init__(self) -> None:
        if self.config.runtime is not RuntimeTarget.LOCAL:
            raise ValueError("LocalExecutor requires OperatorConfig(runtime=RuntimeTarget.LOCAL)")
        self.config.validate()
        if self.browser_profile is not None:
            self.browser_profile = ensure_safe_local_dir(self.browser_profile, purpose="desktop browser profile")

    @classmethod
    def from_env(
        cls,
        *,
        mode: OperatorMode | None = None,
        operator_id: str | None = None,
        bridge_url: str | None = None,
        bridge_token: str | None = None,
        service_secret: str | None = None,
        dotenv_path: Path | None = None,
        lock_dir: Path | None = None,
        session_file: Path | None = None,
        auth: AuthRegistry | None = None,
        submitter: PortalSubmitter | None = None,
        allow_insecure_loopback: bool = False,
        http_client: httpx.Client | None = None,
        lock_backend: LockBackend | None = None,
        secret_store: DesktopSecretStore | None = None,
        browser_channel: str = "auto",
        browser_profile: Path | str | None = None,
        headless: bool = True,
        on_manual_auth: Callable[[str, str, Any], bool] | None = None,
    ) -> LocalExecutor:
        resolved_profile: Path | None = None
        if isinstance(browser_profile, Path):
            resolved_profile = ensure_safe_local_dir(browser_profile, purpose="desktop browser profile")
        elif isinstance(browser_profile, str) and browser_profile.strip():
            raw = browser_profile.strip()
            if "/" in raw or "\\" in raw:
                resolved_profile = ensure_safe_local_dir(Path(raw), purpose="desktop browser profile")
            else:
                resolved_profile = default_desktop_browser_profile_dir(raw)

        cfg = OperatorConfig.from_env(
            runtime=RuntimeTarget.LOCAL,
            mode=mode,
            operator_id=operator_id,
            bridge_url=bridge_url,
            bridge_token=bridge_token,
            service_secret=service_secret,
            session_file=session_file,
            dotenv_path=dotenv_path,
            lock_dir=lock_dir,
            allow_insecure_loopback=allow_insecure_loopback,
            use_desktop_defaults=True,
            secret_store=secret_store,
        )
        if cfg.session_file is None:
            cfg = OperatorConfig(
                bridge_url=cfg.bridge_url,
                bridge_token=cfg.bridge_token,
                operator_id=cfg.operator_id,
                mode=cfg.mode,
                runtime=cfg.runtime,
                schema_version=cfg.schema_version,
                timeout_seconds=cfg.timeout_seconds,
                max_retries=cfg.max_retries,
                max_retry_wait_seconds=cfg.max_retry_wait_seconds,
                queue_limit=cfg.queue_limit,
                allow_insecure_loopback=cfg.allow_insecure_loopback,
                lock_dir=cfg.lock_dir,
                expected_scopes=cfg.expected_scopes,
                service_secret=cfg.service_secret,
                session_file=default_desktop_session_file(cfg.operator_id),
            )
        return cls(
            config=cfg,
            auth=auth or AuthRegistry(),
            submitter=submitter,
            http_client=http_client,
            lock_backend=lock_backend,
            browser_channel=browser_channel,
            browser_profile=resolved_profile,
            headless=headless,
            on_manual_auth=on_manual_auth,
        )

    def _resolve_lock_dir(self) -> Path:
        if self.config.lock_dir is not None:
            return self.config.lock_dir
        return default_desktop_lock_dir()

    def doctor(self, *, enforce_mode_match: bool = True) -> dict[str, Any]:
        with OperatorBridgeClient(self.config, client=self.http_client) as bridge:
            return bridge.doctor(enforce_mode_match=enforce_mode_match)

    def run_batch(
        self,
        *,
        max_jobs: int = 10,
        max_minutes: float = 25.0,
        driver: str = "auto",
        duplicate_guard: DuplicateApplicationGuard | None = None,
        should_stop: Callable[[], str | None] | None = None,
        bridge_override: BatchBridge | None = None,
    ) -> tuple[dict[str, Any], int]:
        """Run the current BatchOperator under a mandatory Windows msvcrt / POSIX fcntl process lock."""
        if not 1 <= max_jobs <= 50:
            raise ValueError("--max-jobs must be 1 to 50")
        if self.config.mode is not OperatorMode.DRY_RUN:
            raise ValueError("Batches work in DRY_RUN only")

        lock_dir = self._resolve_lock_dir()
        ended: list[str] = []

        def _on_stop(*_a: object) -> None:
            if not ended:
                ended.append("INTERRUPTED")

        def _check_stop() -> str | None:
            if ended:
                return ended[0]
            return should_stop() if should_stop is not None else None

        before_term = signal.signal(signal.SIGTERM, _on_stop)
        before_int = signal.signal(signal.SIGINT, _on_stop)
        try:
            with (
                operator_process_lock(lock_dir, self.config.operator_id, backend=self.lock_backend) as proc_lock,
                SecureTempWorkspace(prefix="aky-local-op-"),
            ):
                if bridge_override is not None:
                    report, driver_name = self._execute_batch_with_driver(
                        bridge_override,
                        max_jobs=max_jobs,
                        max_minutes=max_minutes,
                        driver=driver,
                        duplicate_guard=duplicate_guard,
                        should_stop=_check_stop,
                    )
                else:
                    with OperatorBridgeClient(self.config, client=self.http_client) as bridge:
                        report, driver_name = self._execute_batch_with_driver(
                            bridge,
                            max_jobs=max_jobs,
                            max_minutes=max_minutes,
                            driver=driver,
                            duplicate_guard=duplicate_guard,
                            should_stop=_check_stop,
                        )
                out = (
                    {
                        "mode": self.config.mode.value,
                        "runtime": self.config.runtime.value,
                        "operator_id": self.config.operator_id,
                        "lock_backend": proc_lock.backend_name,
                        "driver": driver_name,
                        "profile_mode": "persistent" if self.browser_profile is not None else "isolated",
                    }
                    | report.as_dict()
                    | {"next": NEXT[report.state]}
                )
                return out, EXIT[report.state]
        finally:
            signal.signal(signal.SIGTERM, before_term)
            signal.signal(signal.SIGINT, before_int)

    def _execute_batch_with_driver(
        self,
        bridge: BatchBridge,
        *,
        max_jobs: int,
        max_minutes: float,
        driver: str,
        duplicate_guard: DuplicateApplicationGuard | None,
        should_stop: Callable[[], str | None],
    ) -> tuple[BatchReport, str]:
        if self.submitter is not None:
            operator = BatchOperator(
                bridge,
                self.submitter,
                mode=self.config.mode,
                auth=self.auth,
                duplicate_guard=duplicate_guard,
                should_stop=should_stop,
            )
            return operator.run(max_jobs, max_minutes), "custom"

        with SyntheticPortalServer() as portal:
            name, opened = open_driver(
                portal.base_url,
                driver,
                browser_channel=self.browser_channel,
                profile_dir=self.browser_profile,
                headless=self.headless,
                on_manual_auth=self.on_manual_auth,
            )
            with opened as submitter:
                operator = BatchOperator(
                    bridge,
                    submitter,
                    mode=self.config.mode,
                    auth=self.auth,
                    duplicate_guard=duplicate_guard,
                    should_stop=should_stop,
                )
                return operator.run(max_jobs, max_minutes), name

    def run_full(
        self,
        *,
        postings_dir: Path | None = None,
        out_dir: Path | None = None,
        wait_minutes: float = 15.0,
        max_jobs: int = 10,
        max_minutes: float = 25.0,
        driver: str = "auto",
    ) -> tuple[dict[str, Any], int]:
        """Motor B end-to-end Desktop operation under a single local process lock."""
        if not 1 <= max_jobs <= 50:
            raise ValueError("--max-jobs must be 1 to 50")
        if self.config.mode is not OperatorMode.DRY_RUN:
            raise ValueError("Batches work in DRY_RUN only")
        resolved_postings = postings_dir.expanduser() if postings_dir is not None else default_desktop_postings_dir()
        resolved_out = ensure_safe_local_dir(
            out_dir.expanduser() if out_dir is not None else default_desktop_packages_dir(),
            purpose="CV packages",
        )
        lock_dir = self._resolve_lock_dir()
        ended: list[str] = []

        def _on_stop(*_a: object) -> None:
            if not ended:
                ended.append("INTERRUPTED")

        before_term = signal.signal(signal.SIGTERM, _on_stop)
        before_int = signal.signal(signal.SIGINT, _on_stop)
        try:
            with (
                operator_process_lock(lock_dir, self.config.operator_id, backend=self.lock_backend) as proc_lock,
                SecureTempWorkspace(prefix="aky-local-op-"),
                OperatorBridgeClient(self.config, client=self.http_client) as bridge,
            ):
                bridge.doctor(enforce_mode_match=True)
                intake_res = (
                    platform.intake(bridge, resolved_postings)
                    if resolved_postings.exists()
                    else {"accepted": 0, "refused": []}
                )
                docs_res = platform.collect(bridge, resolved_out, wait_minutes)
                report, driver_name = self._execute_batch_with_driver(
                    bridge,
                    max_jobs=max_jobs,
                    max_minutes=max_minutes,
                    driver=driver,
                    duplicate_guard=None,
                    should_stop=lambda: ended[0] if ended else None,
                )
                applied = (
                    {
                        "mode": self.config.mode.value,
                        "runtime": self.config.runtime.value,
                        "operator_id": self.config.operator_id,
                        "lock_backend": proc_lock.backend_name,
                        "driver": driver_name,
                        "profile_mode": "persistent" if self.browser_profile is not None else "isolated",
                    }
                    | report.as_dict()
                    | {"next": NEXT[report.state]}
                )
                code = EXIT[report.state]
                out: dict[str, Any] = {
                    "mode": self.config.mode.value,
                    "runtime": self.config.runtime.value,
                    "operator_id": self.config.operator_id,
                    "lock_backend": proc_lock.backend_name,
                    "intake": intake_res,
                    "documents": docs_res,
                    "applications": applied,
                    "state": applied["state"],
                    "code": applied["code"],
                }
                if code == 0 and docs_res["pending"]:
                    out["state"], out["code"], code = "PAUSED", "ENGINE_STILL_WORKING", EXIT["PAUSED"]
                out["next"] = NEXT[out["state"]]
                return out, code
        finally:
            signal.signal(signal.SIGTERM, before_term)
            signal.signal(signal.SIGINT, before_int)

    def apply_channel(
        self,
        *,
        job_id: int,
        channel: str | None = None,
        driver: str = "auto",
    ) -> tuple[dict[str, Any], int]:
        """Apply on one recorded channel of an opportunity under mandatory local process lock."""
        if self.config.mode is not OperatorMode.DRY_RUN:
            raise ValueError("Channels work in DRY_RUN only")
        lock_dir = self._resolve_lock_dir()
        with (
            operator_process_lock(lock_dir, self.config.operator_id, backend=self.lock_backend) as proc_lock,
            SecureTempWorkspace(prefix="aky-local-op-"),
            OperatorBridgeClient(self.config, client=self.http_client) as bridge,
        ):
            found = from_records(bridge, job_id, channel)
            if "refused" in found:
                refused = {
                    "job_id": job_id,
                    "outcome": "REFUSED",
                    "code": found["refused"],
                    "real_applications": 0,
                }
                return (
                    {
                        "mode": self.config.mode.value,
                        "runtime": self.config.runtime.value,
                        "operator_id": self.config.operator_id,
                        "lock_backend": proc_lock.backend_name,
                    }
                    | refused
                    | {"channels": found["channels"]},
                    3,
                )
            if self.submitter is not None:
                out = apply_on_channel(
                    bridge,
                    self.submitter,
                    job_id=job_id,
                    target_url=found["target_url"],
                    company=found["company"],
                    title=found["title"],
                )
            else:
                with SyntheticPortalServer() as portal:
                    _, opened = open_driver(
                        portal.base_url,
                        driver,
                        browser_channel=self.browser_channel,
                        profile_dir=self.browser_profile,
                        headless=self.headless,
                        on_manual_auth=self.on_manual_auth,
                    )
                    with opened as submitter:
                        out = apply_on_channel(
                            bridge,
                            submitter,
                            job_id=job_id,
                            target_url=found["target_url"],
                            company=found["company"],
                            title=found["title"],
                        )
        payload = {
            "mode": self.config.mode.value,
            "runtime": self.config.runtime.value,
            "operator_id": self.config.operator_id,
            "lock_backend": proc_lock.backend_name,
        } | out
        return payload, 0 if out["outcome"] == "CONFIRMED" else 3

    def run_once(
        self,
        *,
        limit: int | None = None,
        status_filter: str | None = None,
        duplicate_guard: DuplicateApplicationGuard | None = None,
    ) -> WorkflowSummary:
        """Legacy queue-loop entry point preserved for backwards compatibility."""
        lock_dir = self._resolve_lock_dir()
        with (
            operator_process_lock(lock_dir, self.config.operator_id, backend=self.lock_backend),
            SecureTempWorkspace(prefix="aky-local-op-"),
            OperatorBridgeClient(self.config, client=self.http_client) as bridge,
        ):
            workflow = OperatorWorkflow(
                config=self.config,
                bridge=bridge,
                auth=self.auth,
                submitter=self.submitter,
                duplicate_guard=duplicate_guard,
            )
            return workflow.run_once(limit=limit, status_filter=status_filter)
