"""Cloud-First executor targeting Google-managed Remote Agents (Linux, stateless).

Characteristics:
- Zero dependency on the owner's personal computer, local Chrome, or PowerShell.
- Reads credentials strictly from environment variables / Remote Agents Network Secrets.
- Uses authoritative PostgreSQL Bridge leases; does not rely on persistent local files.
- Keeps all PDF artifacts in memory (``InMemoryPdfPayload``) for Buffer upload.
- Cleans up any ephemeral temporary workspace automatically via ``SecureTempWorkspace``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx

from operators.core.auth import AuthRegistry
from operators.core.bridge_client import OperatorBridgeClient
from operators.core.config import OperatorConfig, OperatorMode, RuntimeTarget
from operators.core.tempfiles import SecureTempWorkspace
from operators.core.workflow import (
    DuplicateApplicationGuard,
    OperatorWorkflow,
    PortalSubmitter,
    WorkflowSummary,
)


@dataclass
class CloudExecutor:
    """Stateless Cloud-First operator executor."""

    config: OperatorConfig
    auth: AuthRegistry
    submitter: PortalSubmitter | None = None
    http_client: httpx.Client | None = None

    def __post_init__(self) -> None:
        if self.config.runtime is not RuntimeTarget.CLOUD:
            raise ValueError("CloudExecutor requires OperatorConfig(runtime=RuntimeTarget.CLOUD)")
        self.config.validate()

    @classmethod
    def from_env(
        cls,
        *,
        mode: OperatorMode | None = None,
        operator_id: str | None = None,
        bridge_url: str | None = None,
        bridge_token: str | None = None,
        auth: AuthRegistry | None = None,
        submitter: PortalSubmitter | None = None,
        allow_insecure_loopback: bool = False,
        http_client: httpx.Client | None = None,
    ) -> CloudExecutor:
        cfg = OperatorConfig.from_env(
            runtime=RuntimeTarget.CLOUD,
            mode=mode,
            operator_id=operator_id,
            bridge_url=bridge_url,
            bridge_token=bridge_token,
            dotenv_path=None,  # Cloud never relies on a local workstation .env file.
            allow_insecure_loopback=allow_insecure_loopback,
        )
        return cls(config=cfg, auth=auth or AuthRegistry(), submitter=submitter, http_client=http_client)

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
        with (
            SecureTempWorkspace(prefix="aky-cloud-op-"),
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
