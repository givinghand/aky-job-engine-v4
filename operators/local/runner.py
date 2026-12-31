"""Optional Local Executor for Linux and Windows workstations.

Preserves local Windows and Linux execution capability without requiring PowerShell
or Windows-only locking primitives:
- Uses ``CrossPlatformLock`` (``fcntl`` on Linux/macOS, ``msvcrt`` on Windows).
- Uses ``SecureTempWorkspace`` for safe temporary file handling and guaranteed cleanup.
- Reads optional gitignored ``.env`` files when running locally.
- Uses the exact same V3 Bridge client, PDF Buffer validator, AuthRegistry, and workflow
  as ``CloudExecutor``.
"""

from __future__ import annotations

import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from operators.core.auth import AuthRegistry
from operators.core.bridge_client import OperatorBridgeClient
from operators.core.config import OperatorConfig, OperatorMode, RuntimeTarget
from operators.core.locking import LockBackend, operator_process_lock
from operators.core.tempfiles import SecureTempWorkspace
from operators.core.workflow import (
    DuplicateApplicationGuard,
    OperatorWorkflow,
    PortalSubmitter,
    WorkflowSummary,
)


@dataclass
class LocalExecutor:
    """Optional cross-platform local workstation executor (Windows & Linux)."""

    config: OperatorConfig
    auth: AuthRegistry
    submitter: PortalSubmitter | None = None
    http_client: httpx.Client | None = None
    lock_backend: LockBackend | None = None

    def __post_init__(self) -> None:
        if self.config.runtime is not RuntimeTarget.LOCAL:
            raise ValueError("LocalExecutor requires OperatorConfig(runtime=RuntimeTarget.LOCAL)")
        self.config.validate()

    @classmethod
    def from_env(
        cls,
        *,
        mode: OperatorMode | None = None,
        operator_id: str | None = None,
        bridge_url: str | None = None,
        bridge_token: str | None = None,
        dotenv_path: Path | None = None,
        auth: AuthRegistry | None = None,
        submitter: PortalSubmitter | None = None,
        allow_insecure_loopback: bool = False,
        http_client: httpx.Client | None = None,
        lock_backend: LockBackend | None = None,
    ) -> LocalExecutor:
        cfg = OperatorConfig.from_env(
            runtime=RuntimeTarget.LOCAL,
            mode=mode,
            operator_id=operator_id,
            bridge_url=bridge_url,
            bridge_token=bridge_token,
            dotenv_path=dotenv_path,
            allow_insecure_loopback=allow_insecure_loopback,
        )
        return cls(
            config=cfg,
            auth=auth or AuthRegistry(),
            submitter=submitter,
            http_client=http_client,
            lock_backend=lock_backend,
        )

    def _resolve_lock_dir(self) -> Path:
        if self.config.lock_dir is not None:
            return self.config.lock_dir
        return Path(tempfile.gettempdir()) / "aky-operator-locks"

    def doctor(self, *, enforce_mode_match: bool = True) -> dict[str, Any]:
        with OperatorBridgeClient(self.config, client=self.http_client) as bridge:
            return bridge.doctor(enforce_mode_match=enforce_mode_match)

    def run_once(
        self,
        *,
        limit: int | None = None,
        status_filter: str | None = None,
        duplicate_guard: DuplicateApplicationGuard | None = None,
    ) -> WorkflowSummary:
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
