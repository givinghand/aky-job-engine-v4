"""One look at every company of the register, without storing anything: what can be read today, and what would fit.

The log gets the register number, codes and counts. Names and postings go only to the owner's own mailbox."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from ..settings import data
from . import classify, sources

WORKERS = 8


def entry_of(record: dict[str, Any], check: dict[str, Any]) -> str:
    return check.get("careers_url") or check.get("jobs_url") or record.get("career_entry_candidate") or ""


def measure(found: sources.Found) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": found.catalog_id,
        "access": found.access,
        "code": found.code,
        "systems": sorted(found.systems),
        "adapter": found.kind,
    }
    batch = found.batch
    if not batch:
        return out
    out |= {
        "listed": batch.listed if batch.listed is not None else len(batch.postings),
        "read": len(batch.postings),
        "opened": batch.opened,
        "unparsed": batch.unparsed,
        "waiting": batch.waiting,
        "skipped": batch.skipped,
        "placeless": batch.placeless,
        "hints": sorted(batch.hints)[:12],
    }
    statuses = {"SHORTLISTED": 0, "REVIEW_REQUIRED": 0, "FILTERED_OUT": 0}
    for p in batch.postings:
        statuses[classify.score(p.title, p.description, p.location, p.workplace_type).status] += 1
    return out | {
        "fit": statuses["SHORTLISTED"],
        "review": statuses["REVIEW_REQUIRED"],
        "out": statuses["FILTERED_OUT"],
    }


def run(limit: int = 200) -> tuple[list[dict[str, Any]], list[str]]:
    """(log-safe records, lines for the owner)."""
    checks = {r["catalog_id"]: r for r in data("registry_verification")}
    rows = data("company_registry")[:limit]

    def one(r: dict[str, Any]) -> sources.Found:
        check = checks.get(r["catalog_id"], {})
        candidate = r.get("career_entry_candidate") or ""
        return sources.examine(r["catalog_id"], r["name"], entry_of(r, check), evidence=(candidate,))

    with ThreadPoolExecutor(WORKERS) as pool:
        found = list(pool.map(one, rows))
    records = [measure(f) for f in found]
    lines = []
    for f, rec in zip(found, records, strict=True):
        lines.append(f"{f.company} | {json.dumps(rec, ensure_ascii=False)} | {f.jobs_url or f.careers_url}")
        for p in f.batch.postings if f.batch else []:
            s = classify.score(p.title, p.description, p.location, p.workplace_type)
            if s.status != "FILTERED_OUT":
                lines.append(f"    {s.total} {s.status} | {p.title} | {p.location} | {p.url}")
    return records, lines
