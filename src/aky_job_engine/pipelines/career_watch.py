"""Looks at the careers pages of the companies in the register, a few per run, each at most once a week.

It reads public pages, obeys robots.txt and leaves a site that refuses alone (career_source.py). Where the company's own
page leads to a list of postings a program may read, that list becomes a source by itself (sources.py); the next
discovery run reads it. It submits nothing.
"""

from __future__ import annotations

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from urllib.parse import urlsplit

import httpx

from ..collectors import COLLECTORS
from ..database import Conn, audit
from ..settings import config
from . import career_source, sources
from .discover import key

WORKERS = 8
RECHECK_DAYS = 7


def _same(a: str, b: str) -> bool:
    x, y = key(a), key(b)
    return bool(x and y) and (x == y or x.startswith(y + " ") or y.startswith(x + " "))


def listed_by_hand(company: str, match_key: str) -> str:
    """The id of a source of config/source_registry.yaml that already reads this company."""
    return next(
        (
            s["id"]
            for s in config("source_registry")["sources"]
            if s["company"] and (_same(s["company"], company) or _same(s["company"], match_key))
        ),
        "",
    )


def _record(conn: Conn, found: sources.Found, match_key: str) -> int:
    """Makes the list that was found a source, or links the one written by hand. Returns how many are new."""
    by_hand = listed_by_hand(found.company, match_key)
    if by_hand:
        conn.execute("update sources set catalog_id = %s where id = %s", (found.catalog_id, by_hand))
        return 0
    if not found.kind or not found.batch:
        return 0
    source_id = f"{found.kind}:{found.catalog_id}"
    # A company moves from one system to another: the old source is no longer read.
    conn.execute(
        "update sources set permitted = false, health = 'DISABLED' where catalog_id = %s and origin = 'REGISTER' and id <> %s",
        (found.catalog_id, source_id),
    )
    return conn.execute(
        """insert into sources (id, type, base_url, terms_url, permitted, polling_interval_minutes, catalog_id, origin, company)
           values (%s,%s,%s,%s,true,720,%s,'REGISTER',%s) on conflict (id) do update set permitted = true,
           base_url = excluded.base_url, terms_url = excluded.terms_url, company = excluded.company""",
        (
            source_id,
            found.kind,
            found.token,
            found.terms_url or config("source_registry")["terms"].get(found.kind) or None,
            found.catalog_id,
            found.company,
        ),
    ).rowcount


def run(conn: Conn, limit: int, client: httpx.Client | None = None) -> dict[str, int]:
    counts = {"looked": 0, "ok": 0, "refused": 0, "error": 0, "changed": 0, "sources": 0, "new_boards": 0}
    rows: list[dict[str, Any]] = conn.execute(
        """select r.catalog_id, r.name, r.match_key, r.record, r.evidence, c.page_hash, c.systems from company_registry r
           left join career_checks c on c.catalog_id = r.catalog_id
           where c.checked_at is null or c.checked_at < now() - make_interval(days => %s)
           order by c.checked_at nulls first, r.priority, r.catalog_id limit %s""",
        (RECHECK_DAYS, limit),
    ).fetchall()
    known = {(s["type"], s["token"].lower()) for s in config("source_registry")["sources"]}
    conn.commit()  # no transaction while waiting for other people's servers

    def look(r: dict[str, Any]) -> sources.Found:
        candidate = r["record"].get("career_entry_candidate") or ""
        entry = r["evidence"].get("careers_url") or r["evidence"].get("jobs_url") or candidate
        return sources.examine(r["catalog_id"], r["name"], entry, client, evidence=(candidate,))

    with ThreadPoolExecutor(WORKERS) as pool:
        seen_all = list(pool.map(look, rows))
    for r, found in zip(rows, seen_all, strict=True):
        page = found.page or career_source.Source(
            "POLICY_BLOCKED" if found.access == "POLICY_BLOCKED" else "ERROR", found.code or "PAGE_NOT_READABLE"
        )
        counts["looked"] += 1
        counts[{"OK": "ok", "POLICY_BLOCKED": "refused"}.get(page.page_status, "error")] += 1
        # The parts that matter, not the text: pages carry dates, counters and session numbers.
        digest = hashlib.sha256(json.dumps([page.careers_url, page.jobs_url, sorted(page.systems.items())]).encode()).hexdigest()  # fmt: skip
        changed = page.page_status == "OK" and bool(r["page_hash"]) and r["page_hash"] != digest
        counts["changed"] += changed
        # A board on a system the engine can read, not written into config/source_registry.yaml by hand.
        boards = {k: t for k, t in page.systems.items() if k in COLLECTORS and t and (k, t.lower()) not in known}
        if boards and boards != {k: t for k, t in (r["systems"] or {}).items() if k in boards}:
            counts["new_boards"] += len(boards)
            audit(conn, "company_registry", r["catalog_id"], "BOARD_FOUND", {"boards": boards})
        new = _record(conn, found, r["match_key"])
        counts["sources"] += new
        if new:
            audit(conn, "company_registry", r["catalog_id"], "SOURCE_ADDED", {"type": found.kind})
        batch = found.batch
        url = found.token if found.kind == "site" else found.jobs_url or found.careers_url
        conn.execute(
            """insert into career_checks (catalog_id, page_status, reason, careers_url, systems, page_hash, access, code,
                 adapter, jobs_url, terms_url, listed) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
               on conflict (catalog_id) do update set checked_at = now(), page_status = excluded.page_status,
                 reason = excluded.reason, careers_url = excluded.careers_url, systems = excluded.systems,
                 page_hash = case when excluded.page_status = 'OK' then excluded.page_hash else career_checks.page_hash end,
                 access = excluded.access, code = excluded.code, adapter = excluded.adapter, jobs_url = excluded.jobs_url,
                 terms_url = excluded.terms_url, listed = excluded.listed,
                 changed_at = case when %s then now() else career_checks.changed_at end""",
            (
                r["catalog_id"],
                page.page_status,
                page.reason[:60],
                page.careers_url[:500],
                json.dumps(page.systems),
                digest if page.page_status == "OK" else "",
                found.access,
                found.code[:60],
                found.kind,
                url[:500] if urlsplit(url).scheme == "https" else "",
                found.terms_url[:500],
                None if not batch else batch.listed if batch.listed is not None else len(batch.postings),
                changed,
            ),
        )
        conn.commit()
    return counts
