"""Configuration and safe non-PII logging helpers for AKY V4 operators."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

import yaml

OPERATOR_ID_RE = re.compile(r"^[a-z0-9_-]{2,40}$")
BRIDGE_TOKEN_RE = re.compile(r"^aky_[0-9a-f]{64}$")
ALLOWED_SCOPES = frozenset({"read", "intake", "claim", "write_jd", "pack", "result"})
DEFAULT_DRY_RUN_SCOPES = ("read", "intake")


class OperatorMode(StrEnum):
    DRY_RUN = "DRY_RUN"
    LIVE = "LIVE"


class RuntimeTarget(StrEnum):
    CLOUD = "cloud"
    LOCAL = "local"


CLOUD_CONFIG = Path(__file__).resolve().parents[1] / "cloud" / "remote_agent_config.yaml"
DESKTOP_CONFIG = Path(__file__).resolve().parents[1] / "local" / "desktop_config.yaml"


def cloud_defaults(path: Path | None = None) -> dict[str, str]:
    """The public values of the cloud deployment. Secrets are never read from a file, and LIVE never comes from one."""
    data = yaml.safe_load((path or CLOUD_CONFIG).read_text(encoding="utf-8"))["defaults"]
    if data.get("mode") != OperatorMode.DRY_RUN.value:
        raise ValueError("The deployment file may only say DRY_RUN")
    return {
        "AKY_BRIDGE_URL": str(data["bridge_url"]),
        "AKY_OPERATOR_ID": str(data["operator_id"]),
        "AKY_MODE": OperatorMode.DRY_RUN.value,
    }


def desktop_defaults(path: Path | None = None) -> dict[str, str]:
    """Public, non-secret defaults for the Windows/local Desktop operator (antigravity-desktop-v4)."""
    data = yaml.safe_load((path or DESKTOP_CONFIG).read_text(encoding="utf-8"))["defaults"]
    if data.get("mode") != OperatorMode.DRY_RUN.value:
        raise ValueError("The desktop deployment file may only say DRY_RUN")
    return {
        "AKY_BRIDGE_URL": str(data["bridge_url"]),
        "AKY_OPERATOR_ID": str(data["operator_id"]),
        "AKY_MODE": OperatorMode.DRY_RUN.value,
    }


def parse_dotenv_file(path: Path) -> dict[str, str]:
    """Read simple KEY=VALUE lines from an optional local .env file without mutating os.environ."""
    if not path.is_file():
        return {}
    out: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in {"'", '"'}:
            val = val[1:-1]
        if key:
            out[key] = val
    return out


@dataclass(frozen=True)
class OperatorConfig:
    """Immutable runtime configuration shared by Cloud and Local executors.

    DRY_RUN is always the default. Secrets are never included in repr() or safe_summary().
    """

    bridge_url: str
    bridge_token: str = field(default="", repr=False)
    operator_id: str = "cloud-op"
    mode: OperatorMode = OperatorMode.DRY_RUN
    runtime: RuntimeTarget = RuntimeTarget.CLOUD
    schema_version: str = "3.0"
    timeout_seconds: float = 30.0
    max_retries: int = 3
    max_retry_wait_seconds: float = 60.0
    queue_limit: int = 10
    allow_insecure_loopback: bool = False
    lock_dir: Path | None = None
    expected_scopes: tuple[str, ...] = DEFAULT_DRY_RUN_SCOPES
    service_secret: str = field(default="", repr=False)
    session_file: Path | None = None

    def validate(self) -> None:
        if not self.bridge_url:
            raise ValueError("AKY_BRIDGE_URL is required")
        if not self.bridge_url.startswith("https://"):
            is_loopback = self.bridge_url.startswith(("http://127.0.0.1:", "http://localhost:"))
            if not (self.allow_insecure_loopback and is_loopback):
                raise ValueError("Bridge URL must use https:// (or explicit loopback in test mode)")
        if self.service_secret:
            if not BRIDGE_TOKEN_RE.match(self.service_secret):
                raise ValueError("AKY_SERVICE_SECRET must match contract format (aky_ + 64 lowercase hex chars)")
            if self.mode is not OperatorMode.DRY_RUN:
                raise ValueError("A service identity works in DRY_RUN only")
        elif not self.bridge_token:
            raise ValueError("AKY_SERVICE_SECRET (or a short-lived AKY_BRIDGE_TOKEN) is required")
        elif not BRIDGE_TOKEN_RE.match(self.bridge_token):
            raise ValueError("AKY_BRIDGE_TOKEN must match contract format (aky_ + 64 lowercase hex chars)")
        if not OPERATOR_ID_RE.match(self.operator_id):
            raise ValueError("operator_id must match ^[a-z0-9_-]{2,40}$")
        if self.schema_version != "3.0":
            raise ValueError("Only Bridge schema_version 3.0 is supported")
        if not (1 <= self.queue_limit <= 10):
            raise ValueError("queue_limit must be between 1 and 10")
        unknown = set(self.expected_scopes) - ALLOWED_SCOPES
        if unknown:
            raise ValueError(f"Unknown bridge scopes: {sorted(unknown)}")

    def safe_summary(self) -> dict[str, Any]:
        """Public-safe metadata suitable for logs in a public repository."""
        return {
            "operator_id": self.operator_id,
            "mode": self.mode.value,
            "runtime": self.runtime.value,
            "schema_version": self.schema_version,
            "queue_limit": self.queue_limit,
            "token_configured": bool(self.bridge_token),
            "service_identity": bool(self.service_secret),
            "expected_scopes": list(self.expected_scopes),
        }

    @classmethod
    def from_env(
        cls,
        *,
        runtime: RuntimeTarget = RuntimeTarget.CLOUD,
        mode: OperatorMode | None = None,
        operator_id: str | None = None,
        bridge_url: str | None = None,
        bridge_token: str | None = None,
        service_secret: str | None = None,
        session_file: Path | None = None,
        dotenv_path: Path | None = None,
        lock_dir: Path | None = None,
        allow_insecure_loopback: bool = False,
        use_desktop_defaults: bool = False,
        secret_store: Any = None,
    ) -> OperatorConfig:
        file_env = parse_dotenv_file(dotenv_path) if dotenv_path else {}

        def get(name: str, default: str = "") -> str:
            """Pasted values often bring a space or a line break along. A blank value counts as not set."""
            return os.environ.get(name, "").strip() or file_env.get(name, "").strip() or default

        if runtime is RuntimeTarget.CLOUD:
            public = cloud_defaults()
        elif use_desktop_defaults:
            public = desktop_defaults()
        else:
            public = {}

        named = {v for v in (get("AKY_MODE").upper(), get("AKY_OPERATOR_MODE").upper()) if v}
        if mode is None and len(named) > 1:
            raise ValueError("AKY_MODE and AKY_OPERATOR_MODE disagree")
        raw_mode = mode.value if mode is not None else (named.pop() if named else public.get("AKY_MODE", "DRY_RUN"))
        try:
            resolved_mode = OperatorMode(raw_mode)
        except ValueError as exc:
            raise ValueError(f"Unsupported AKY_MODE: {raw_mode!r}") from exc

        resolved_id = operator_id or get("AKY_OPERATOR_ID", public.get("AKY_OPERATOR_ID", "local-op"))
        resolved_url = (bridge_url or get("AKY_BRIDGE_URL", public.get("AKY_BRIDGE_URL", ""))).rstrip("/")
        resolved_token = (bridge_token or get("AKY_BRIDGE_TOKEN")).strip()
        # A token given in code is a deliberate choice; between the two variables the lasting identity wins.
        resolved_secret = (service_secret or ("" if bridge_token else get("AKY_SERVICE_SECRET"))).strip()
        if (
            not resolved_secret
            and not resolved_token
            and runtime is RuntimeTarget.LOCAL
            and (use_desktop_defaults or secret_store is not None)
        ):
            from operators.local.secret_store import load_desktop_secret

            stored = load_desktop_secret(resolved_id, store=secret_store)
            if stored:
                resolved_secret = stored
        raw_scopes = get("AKY_OPERATOR_SCOPES", "")
        scopes = tuple(s.strip() for s in raw_scopes.split(",") if s.strip()) if raw_scopes else DEFAULT_DRY_RUN_SCOPES
        raw_lock_dir = get("AKY_OPERATOR_LOCK_DIR", "")
        resolved_lock_dir = lock_dir if lock_dir is not None else (Path(raw_lock_dir) if raw_lock_dir else None)

        return cls(
            bridge_url=resolved_url,
            bridge_token=resolved_token,
            operator_id=resolved_id,
            mode=resolved_mode,
            runtime=runtime,
            timeout_seconds=float(get("AKY_BRIDGE_TIMEOUT", "30")),
            max_retries=int(get("AKY_BRIDGE_MAX_RETRIES", "3")),
            queue_limit=int(get("AKY_OPERATOR_QUEUE_LIMIT", "10")),
            allow_insecure_loopback=allow_insecure_loopback
            or get("AKY_ALLOW_LOOPBACK", "").lower() in {"1", "true", "yes"},
            lock_dir=resolved_lock_dir,
            expected_scopes=scopes,
            service_secret=resolved_secret,
            session_file=session_file,
        )


def format_safe_event(event: str, **fields: Any) -> str:
    """Emit structured JSON logs containing only codes, counts, and identifiers (no secrets or PII)."""
    forbidden_keys = {
        "token",
        "authorization",
        "password",
        "secret",
        "email",
        "phone",
        "full_name",
        "title",
        "company",
        "employer",
        "url",
        "source_url",
        "apply_url",
        "full_text",
        "cv",
        "cookie",
    }
    safe: dict[str, Any] = {
        "ts": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "event": event,
    }
    for key, value in fields.items():
        if key.lower() in forbidden_keys:
            continue
        safe[key] = value
    return json.dumps(safe, sort_keys=True, separators=(",", ":"))
