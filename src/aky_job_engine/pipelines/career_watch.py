"""Looks at the careers pages of the companies in the register, a few per run, each at most once a week.

It reads public pages, obeys robots.txt and leaves a site that refuses alone (career_source.py). It tells the owner
when a page changed or when a company has a board that a program may read. It submits nothing and adds no source by itself.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

import httpx

from operators.core.auth import is_restricted_url

from ..collectors import COLLECTORS
from ..database import Conn, audit
from ..settings import config
from . import career_source


def run(conn: Conn, limit: int, client: httpx.Client | None = None) -> dict[str, int]:
    counts = {"looked": 0, "ok": 0, "refused": 0, "error": 0, "changed": 0, "new_boards": 0}
    known = {(s["type"], s["token"].lower()) for s in config("source_registry")["sources"]}
    rows: list[dict[str, Any]] = conn.execute(
        """select r.catalog_id, r.evidence, c.page_hash, c.systems, c.checked_at from company_registry r
           left join career_checks c on c.catalog_id = r.catalog_id where c.checked_at is null or c.checked_at < now() - interval '7 days'
           order by c.checked_at nulls first, r.priority, r.catalog_id limit %s""",
        (limit,),
    ).fetchall()
    conn.commit()  # no transaction while waiting for other people's servers
    web = client or httpx.Client(timeout=15, follow_redirects=True, headers={"User-Agent": career_source.AGENT})
    for r in rows:
        entry = r["evidence"].get("careers_url") or r["evidence"].get("jobs_url") or ""
        try:
            refused = is_restricted_url(entry)
            seen = (
                career_source.Source("POLICY_BLOCKED", "RESTRICTED_PLATFORM")
                if refused
                else career_source.read(entry, web)
            )
        except Exception:  # one odd page is not a reason to skip the next company
            seen = career_source.Source("ERROR", "PAGE_NOT_READABLE")
        counts["looked"] += 1
        counts[{"OK": "ok", "POLICY_BLOCKED": "refused"}.get(seen.page_status, "error")] += 1
        # The parts that matter, not the text: pages carry dates, counters and session numbers.
        digest = hashlib.sha256(json.dumps([seen.careers_url, seen.jobs_url, sorted(seen.systems.items())]).encode()).hexdigest()  # fmt: skip
        changed = seen.page_status == "OK" and bool(r["page_hash"]) and r["page_hash"] != digest
        counts["changed"] += changed
        boards = {k: t for k, t in seen.systems.items() if k in COLLECTORS and t and (k, t.lower()) not in known}
        if boards and boards != {k: t for k, t in (r["systems"] or {}).items() if k in boards}:
            counts["new_boards"] += len(boards)
            audit(conn, "company_registry", r["catalog_id"], "BOARD_FOUND", {"boards": boards})
        conn.execute(
            """insert into career_checks (catalog_id, page_status, reason, careers_url, systems, page_hash) values (%s,%s,%s,%s,%s,%s)
               on conflict (catalog_id) do update set checked_at = now(), page_status = excluded.page_status, reason = excluded.reason,
                 careers_url = excluded.careers_url, systems = excluded.systems,
                 page_hash = case when excluded.page_status = 'OK' then excluded.page_hash else career_checks.page_hash end,
                 changed_at = case when %s then now() else career_checks.changed_at end""",
            (r["catalog_id"], seen.page_status, seen.reason[:60], seen.careers_url[:500], json.dumps(seen.systems),
             digest if seen.page_status == "OK" else "", changed),
        )  # fmt: skip
        conn.commit()
    return counts
