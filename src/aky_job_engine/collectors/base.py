from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import httpx

from ..models import Batch, Posting
from ..net import SourceError

Collector = Callable[[dict[str, Any], httpx.Client | None], Batch]


def when(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    try:
        if isinstance(value, int | float):
            return datetime.fromtimestamp(value / 1000, UTC)
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    except (ValueError, OverflowError, OSError):
        return None


def collect(rows: Any, build: Callable[[dict[str, Any]], Posting | None], complete: bool = True) -> Batch:
    """One malformed posting must not lose the rest of the board."""
    if not isinstance(rows, list):
        raise SourceError("UNEXPECTED_FORMAT")
    batch = Batch(complete=complete)
    for row in rows:
        try:
            posting = build(row)
        except (KeyError, TypeError, ValueError, AttributeError, SourceError):
            batch.skipped += 1
            batch.complete = False
            continue
        if posting:
            batch.postings.append(posting)
    return batch
