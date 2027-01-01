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

ACCESS_RESTRICTED_CODES = frozenset(
    {"ROBOTS_TXT", "BOT_CHECK", "HTTP_401", "HTTP_403", "HTTP_429", "RESTRICTED_PLATFORM"}
)
INVALID_URL_CODES = frozenset(
    {"HTTP_404", "HTTP_410", "HOST_NOT_ALLOWED", "NO_OFFICIAL_ENTRY", "NO_CAREERS_PAGE_FOUND", "MISSING"}
)
TRANSIENT_OUTAGE_CODES = frozenset({"HTTP_500", "HTTP_502", "HTTP_503", "HTTP_504"})
NETWORK_ERROR_CODES = frozenset(
    {"NETWORK_ERROR", "CONNECTERROR", "CONNECTTIMEOUT", "READTIMEOUT", "TIMEOUTEXCEPTION", "REMOTEPROTOCOLERROR"}
)
PARSE_ERROR_CODES = frozenset({"NO_JOBPOSTING_DATA", "PARSE_ERROR", "JSONDECODEERROR", "VALUEERROR"})


def classify_source_outcome(access: str, code: str = "", batch: Batch | None = None) -> str:
    """Classify a source scan into explicit diagnostic states so unreadable sources never masquerade as empty lists.

    Categories:
    - ``OK``: real postings read (or already known present).
    - ``EMPTY_LIST``: confirmed complete read with genuinely zero open jobs.
    - ``LISTED_DETAILS_UNREAD``: job list found, but detail pages could not be opened/read.
    - ``PARSE_ERROR``: job detail pages opened, but structured posting data could not be parsed.
    - ``NETWORK_ERROR``: transport/connection/timeout error.
    - ``ACCESS_RESTRICTED``: 401/403/429, robots.txt, bot check, or restricted platform policy.
    - ``INVALID_SOURCE_URL``: 404/410, invalid host, or missing careers entry.
    - ``TRANSIENT_OUTAGE``: 5xx temporary server outage.
    """
    norm_code = (code or (batch.error if batch else "") or "").upper()
    if access == "POLICY_BLOCKED" or norm_code in ACCESS_RESTRICTED_CODES:
        return "ACCESS_RESTRICTED"
    if norm_code in TRANSIENT_OUTAGE_CODES:
        return "TRANSIENT_OUTAGE"
    if norm_code in NETWORK_ERROR_CODES:
        return "NETWORK_ERROR"
    if access == "MISSING" or norm_code in INVALID_URL_CODES:
        return "INVALID_SOURCE_URL"
    if norm_code in PARSE_ERROR_CODES or (batch and batch.opened > 0 and batch.unparsed == batch.opened):
        return "PARSE_ERROR"
    if batch is not None:
        if batch.postings or batch.present:
            return "OK"
        if norm_code in {"LISTED_DETAILS_UNREAD", "NO_MATCHING_JOB_DETAILS"} or (
            (batch.listed or 0) > 0 and (batch.skipped > 0 or batch.opened == 0)
        ):
            return "LISTED_DETAILS_UNREAD"
        if batch.complete and not norm_code and (batch.listed or 0) == 0:
            return "EMPTY_LIST"
        return "LISTED_DETAILS_UNREAD"
    if access == "NO_JOBS":
        return "EMPTY_LIST"
    if access == "OK":
        return "OK"
    return "LISTED_DETAILS_UNREAD" if access == "UNREAD" else "NETWORK_ERROR"


def _access_for_batch(batch: Batch, kind: str) -> tuple[str, str]:
    """Never mark a source whose details could not be read or parsed as a healthy empty list."""
    if batch.postings or batch.present:
        return "OK", batch.error
    if batch.error in ACCESS_RESTRICTED_CODES:
        return "POLICY_BLOCKED", batch.error
    if batch.error in PARSE_ERROR_CODES or (batch.opened > 0 and batch.unparsed == batch.opened):
        return "UNREAD", batch.error or "NO_JOBPOSTING_DATA"
    if batch.listed:
        if batch.complete and not (batch.error or batch.skipped or batch.unparsed or batch.opened):
            return "OK", ""  # the whole list was read and no title was worth opening
        return "UNREAD", batch.error or "LISTED_DETAILS_UNREAD"
    if kind != "site" and batch.complete and not batch.error:
        return "NO_JOBS", ""
    return "UNREAD", batch.error or "NO_LIST_FOUND"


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
                out.access, out.code = _access_for_batch(batch, kind)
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
