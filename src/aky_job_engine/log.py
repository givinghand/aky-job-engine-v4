"""Structured logs. Only whitelisted keys get through, so text bodies and addresses cannot leak."""

from __future__ import annotations

import json
import os
import sys
from typing import Any

SAFE_KEYS = {
    "workflow",
    "run_id",
    "entity_id",
    "operation",
    "duration_ms",
    "attempt",
    "status",
    "error_code",
    "source",
    "fetched",
    "new",
    "updated",
    "closed",
    "count",
    "model",
    "truncated",
    "action",
    "state",
}


def log(operation: str, status: str = "ok", **fields: Any) -> None:
    dropped = sorted(set(fields) - SAFE_KEYS)
    record: dict[str, Any] = {
        "operation": operation,
        "status": status,
        "run_id": os.environ.get("GITHUB_RUN_ID", "local"),
    }
    record |= {k: v for k, v in fields.items() if k in SAFE_KEYS and v is not None}
    if dropped:
        record["dropped_fields"] = len(dropped)
    print(json.dumps(record, ensure_ascii=False, default=str), file=sys.stderr, flush=True)


def error_code(exc: BaseException) -> str:
    """A class name or an UPPER_CASE code, never the message: messages can hold addresses or URLs with keys."""
    text = str(exc).split(":")[0]
    return text if text and text.replace("_", "").isalnum() and text.isupper() else type(exc).__name__
