"""From a company's official careers page to a readable list of its postings.

`examine` only reads and returns; it writes nothing. Nothing here applies anywhere or gives permission to."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import httpx

from operators.core.auth import is_restricted_url

from ..collectors import COLLECTORS
from ..collectors.web import public
from ..log import error_code
from ..models import Batch
from . import career_source, classify

# Systems that answer through their own documented list, before any page of the site is read.
LISTS = ("greenhouse", "lever", "ashby", "smartrecruiters", "recruitee", "personio", "workable")
# A job portal of these systems asks for an account before a form can be sent.
ACCOUNT_SYSTEMS = ("workday", "successfactors", "oracle", "taleo", "icims", "avature", "cornerstone")
PER_COMPANY_SECONDS = 90
MAX_TRIES = 3


@dataclass
class Found:
    catalog_id: str
    company: str
    access: str = "ERROR"  # OK | NO_JOBS | ERROR | POLICY_BLOCKED | MISSING
    code: str = ""
    careers_url: str = ""
    jobs_url: str = ""
    terms_url: str = ""
    systems: dict[str, str] = field(default_factory=dict)
    kind: str = ""  # the collector that read the postings
    token: str = ""
    batch: Batch | None = None
    page: career_source.Source | None = None


def country() -> str | None:
    """A large board is asked for Türkiye only as long as the search stays in Istanbul."""
    return "tr" if classify.areas() == ("ISTANBUL",) else None


def company_name(name: str) -> str:
    """'Brand — Country / Parent' in the register is the brand on a posting."""
    return name.split(" — ")[0].strip()


def candidates(seen: career_source.Source) -> list[tuple[str, str]]:
    """Ways to read this company's postings, the documented lists first."""
    out = [(k, t) for k, t in seen.systems.items() if k in LISTS and t]
    pages = [*seen.boards, seen.jobs_url, seen.careers_url]
    if "teamtailor" in seen.systems:
        out += [("teamtailor", urlsplit(u).netloc) for u in pages if u and "teamtailor" not in urlsplit(u).path][:2]
    out += [("site", u) for u in pages if u and public(u)]
    # One try per host for a site: a second page of it has the same sitemap.
    unique: dict[tuple[str, str], tuple[str, str]] = {}
    for kind, token in out:
        unique.setdefault((kind, urlsplit(token).netloc if kind == "site" else token.lower()), (kind, token))
    return list(unique.values())


def examine(
    catalog_id: str,
    name: str,
    entry: str,
    client: httpx.Client | None = None,
    details: int = 15,
    evidence: tuple[str, ...] = (),
) -> Found:
    out = Found(catalog_id, company_name(name))
    if entry and is_restricted_url(entry):
        out.access, out.code = "POLICY_BLOCKED", "RESTRICTED_PLATFORM"
        return out
    web = client or httpx.Client(timeout=15, follow_redirects=True, headers={"User-Agent": career_source.AGENT})
    try:
        seen = career_source.read(entry, web, evidence)
        out.page = seen
        out.access, out.code = seen.page_status, seen.reason
        out.careers_url, out.jobs_url, out.terms_url = seen.careers_url, seen.jobs_url, seen.terms_url
        out.systems = seen.systems
        if seen.page_status != "OK":
            return out
        started, failure = time.monotonic(), ""
        for kind, token in candidates(seen)[:MAX_TRIES]:
            src: dict[str, Any] = {"id": f"{kind}:{catalog_id}", "token": token, "company": out.company}
            src["details"] = details
            if kind == "smartrecruiters":
                src["country"] = country()
            try:
                batch = COLLECTORS[kind](src, client)
            except Exception as exc:  # one company's odd answer is not a reason to stop
                failure = failure or error_code(exc)
                continue
            if batch.postings or batch.listed or kind != "site":
                out.kind, out.token, out.batch = kind, token, batch
                out.access = "OK" if batch.postings or batch.listed else "NO_JOBS"
                out.code = batch.error
                return out
            if time.monotonic() - started > PER_COMPANY_SECONDS:
                break
        # The page answered, the postings did not: say why.
        out.access = "POLICY_BLOCKED" if failure in ("ROBOTS_TXT", "BOT_CHECK", "HTTP_403", "HTTP_429") else "UNREAD"
        out.code = failure or "NO_LIST_FOUND"
        return out
    except Exception as exc:
        out.access, out.code = "ERROR", error_code(exc)
        return out
    finally:
        if client is None:
            web.close()
