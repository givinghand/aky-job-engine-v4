"""The company source registry of the outside research, read from one file in the private bucket.

The engine does no web research of its own here: the file says where each company of the register publishes its postings.
Every portal of a company (global, Türkiye, subsidiaries) becomes its own source that the next discovery reads with the
usual rules (robots.txt, a refusal ends it). Nothing an entry names is treated as a documented API: a system is asked
through its documented list only when this engine already has a reader for it, and everything else is read as a website.
A source that works is not touched, an empty field overwrites nothing, and importing the same file twice changes nothing.
docs/SOURCE_IMPORT.md has the format. Returns counts and codes only, never a company or an address.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any
from urllib.parse import urlsplit

from operators.core.auth import is_restricted_url

from ..adapters.storage import Storage, StorageError
from ..database import Conn, audit
from ..settings import config
from . import career_source, sources
from .career_watch import listed_by_hand

FILE = "sources/verified_sources.json"
MAX_BYTES = 2_000_000
BLOCKED = "verified_blocked_or_restricted"
# One posting, not a list of postings.
SINGLE = re.compile(r"/jobs?/\d{3,}(/|$)|/(jobs?|vacanc\w*|positions?|details?)/[^/]*\d{5,}[^/]*(/job)?$|[?&](job|req)_?id=", re.I)  # fmt: skip


def parse(raw: bytes) -> list[dict[str, Any]]:
    if len(raw) > MAX_BYTES:
        raise ValueError("SOURCE_FILE_TOO_LARGE")
    try:
        doc = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ValueError("SOURCE_FILE_NOT_JSON") from None
    rows = doc.get("companies") if isinstance(doc, dict) else None
    if not isinstance(rows, list) or not rows or not all(isinstance(r, dict) and r.get("id") for r in rows):
        raise ValueError("SOURCE_FILE_HAS_NO_COMPANIES")
    return rows


def _https(url: Any) -> str:
    url = str(url or "").strip()
    parts = urlsplit(url)
    return url if parts.scheme == "https" and parts.hostname and len(url) <= 500 else ""


def reader(url: str, provider: str) -> tuple[str, str]:
    """(kind, token) of the collector that reads this portal."""
    for kind, rx in career_source.OPEN.items():
        m = re.search(rx, url, re.I)
        if m and m[1].lower() not in career_source.RESERVED:
            return kind, m[1]
    host = urlsplit(url).netloc.lower()
    if host.endswith(".teamtailor.com") or "teamtailor" in provider.lower():
        return "teamtailor", host
    return "site", url


def identity(kind: str, token: str) -> tuple[str, str]:
    """Two entries with the same identity are one source. A website is read through its sitemap, so the host counts."""
    return kind, urlsplit(token).netloc.lower() if kind == "site" else token.lower()


def portals(entry: dict[str, Any]) -> tuple[list[tuple[str, str, str, str]], dict[str, int]]:
    """[(part, kind, token, address)] of one company and why other addresses were left out."""
    provider = str(entry.get("ats_provider") or "")
    wanted = [("", entry.get("direct_job_listings_url") or entry.get("official_careers_page"), provider)]
    wanted.append(("tr", entry.get("turkey_careers_page"), ""))
    for sub in entry.get("subsidiary_career_portals") or []:
        wanted.append(
            ("sub", sub.get("direct_job_listings_url") or sub.get("careers_url"), str(sub.get("ats_provider") or ""))
        )
    sample = str((entry.get("listing_visibility_evidence") or {}).get("sample_job_url") or "")
    out: list[tuple[str, str, str, str]] = []
    left: dict[str, int] = {}
    seen: set[tuple[str, str]] = set()
    for part, raw, system in wanted:
        if not raw:
            continue
        url = _https(raw)
        if not url:
            code = "NOT_HTTPS"
        elif is_restricted_url(url):
            code = "RESTRICTED_PLATFORM"
        else:
            kind, token = reader(url, system)
            if kind in ("site", "teamtailor") and (url == sample or (kind == "site" and SINGLE.search(url))):
                code = "SINGLE_POSTING"
            elif identity(kind, token) in seen:
                code = "SAME_PORTAL"
            else:
                seen.add(identity(kind, token))
                out.append((part, kind, token, url))
                continue
        left[code] = left.get(code, 0) + 1
    return out, left


def _existing(conn: Conn) -> dict[tuple[str, str], dict[str, Any]]:
    rows = conn.execute(
        "select id, type, base_url, catalog_id, origin, health, listed, permitted from sources"
    ).fetchall()
    by_hand = {s["id"]: s["token"] for s in config("source_registry")["sources"]}
    out = {}
    for r in rows:
        token = by_hand.get(r["id"]) if r["origin"] == "CONFIG" else r["base_url"]
        if r["permitted"] and token:
            out[identity(r["type"], token)] = r
    return out


def run(conn: Conn, store: Storage) -> dict[str, Any]:
    out: dict[str, Any] = {"file": "READ", "looked": 0, "sources": 0, "merged": 0, "kept_working": 0, "blocked": 0,
                           "without_portal": 0, "unknown": 0, "priority_differs": 0, "left_out": {}, "error": 0}  # fmt: skip
    try:
        raw = store.get(FILE)
    except (FileNotFoundError, StorageError) as exc:
        if isinstance(exc, StorageError) and str(exc) not in ("STORAGE_HTTP_400", "STORAGE_HTTP_404"):
            raise
        return out | {"file": "NOT_DELIVERED"}
    register = {
        r["catalog_id"]: r for r in conn.execute("select catalog_id, name, match_key, priority from company_registry")
    }
    existing = _existing(conn)
    for entry in parse(raw):
        out["looked"] += 1
        company = register.get(str(entry["id"]))
        if not company:
            out["unknown"] += 1
            continue
        out["priority_differs"] += str(entry.get("priority")) != str(company["priority"])
        cid, brand = company["catalog_id"], sources.company_name(company["name"])
        found, left = portals(entry)
        for code, n in left.items():
            out["left_out"][code] = out["left_out"].get(code, 0) + n
        hand = listed_by_hand(brand, company["match_key"])
        if hand:
            conn.execute("update sources set catalog_id = %s where id = %s and catalog_id is distinct from %s", (cid, hand, cid))  # fmt: skip
        working = conn.execute(
            """select count(*) as n from sources where catalog_id = %s and permitted and health in ('OK','DEGRADED')
               and coalesce(listed, 0) > 0""",
            (cid,),
        ).fetchone()
        works = bool(working and working["n"])
        blocked = entry.get("verification_status") == BLOCKED
        added = 0
        if blocked:
            out["blocked"] += not works
        elif not found:
            out["without_portal"] += 1
        kept: list[str] = []
        for part, kind, token, _url in [] if blocked else found:
            key = identity(kind, token)
            if known := existing.get(key):
                if not known["catalog_id"]:
                    conn.execute("update sources set catalog_id = %s where id = %s", (cid, known["id"]))
                out["merged"] += 1
                kept.append(known["id"])
                continue
            # The main portal of a company whose source already delivers is only another way to the same list.
            if works and part == "":
                out["kept_working"] += 1
                continue
            source_id = f"{kind}:{cid}"
            if conn.execute("select 1 from sources where id = %s", (source_id,)).fetchone():
                source_id += ":" + hashlib.sha256("\x1f".join(key).encode()).hexdigest()[:8]
            conn.execute(
                """insert into sources (id, type, base_url, terms_url, permitted, polling_interval_minutes, catalog_id,
                     origin, company) values (%s,%s,%s,%s,true,720,%s,'REGISTER',%s)
                   on conflict (id) do update set permitted = true, base_url = excluded.base_url""",
                (source_id, kind, token, config("source_registry")["terms"].get(kind), cid, brand),
            )
            existing[key] = {"id": source_id, "catalog_id": cid}
            kept.append(source_id)
            added += 1
        out["sources"] += added
        # An earlier source of this company that never delivered gives way to the portals of the research.
        if added and not works:
            conn.execute(
                """update sources set permitted = false, health = 'DISABLED' where catalog_id = %s and origin = 'REGISTER'
                   and not id = any(%s) and coalesce(listed, 0) = 0""",
                (cid, kept),
            )
        careers = _https(entry.get("official_careers_page"))
        jobs = _https(entry.get("direct_job_listings_url"))
        access = "POLICY_BLOCKED" if blocked else "IMPORTED" if added else ""
        conn.execute(
            """insert into career_checks (catalog_id, page_status, reason, careers_url, jobs_url, access, research)
               values (%(id)s, %(page)s, 'OUTSIDE_RESEARCH', %(careers)s, %(jobs)s, %(access)s, %(research)s)
               on conflict (catalog_id) do update set research = excluded.research,
                 careers_url = coalesce(nullif(excluded.careers_url, ''), career_checks.careers_url),
                 jobs_url = case when %(works)s then career_checks.jobs_url
                   else coalesce(nullif(excluded.jobs_url, ''), career_checks.jobs_url) end,
                 access = case when %(works)s or excluded.access = '' then career_checks.access else excluded.access end,
                 code = case when %(works)s or excluded.access = '' then career_checks.code else '' end""",
            {"id": cid, "page": "POLICY_BLOCKED" if blocked else "OK" if found else "MISSING", "careers": careers,
             "jobs": jobs, "access": access, "research": json.dumps(entry, ensure_ascii=False), "works": works},
        )  # fmt: skip
    if out["sources"]:
        audit(conn, "company_registry", "all", "SOURCES_IMPORTED", {"sources": out["sources"], "merged": out["merged"]})
    conn.commit()
    return out
