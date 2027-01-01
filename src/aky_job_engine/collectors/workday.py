"""Public Workday CXS job-board discovery collector (read-only, no login, no form submission).

Workday career portals require an account to *apply*, not to *discover* open postings.
This collector reads the public CXS JSON listing endpoint and fetches full job descriptions
for matching titles without bypassing any access control.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit

import httpx

from ..models import Batch, Posting
from ..net import SourceError, to_text
from .base import collect, when

WORKDAY_URL = re.compile(
    r"^https://(?P<host>[a-z0-9-]+\.wd\d+\.myworkdayjobs\.com)(?:/[a-z]{2}(?:-[A-Z]{2})?)?/(?P<site>[^/?#]+)",
    re.I,
)
MAX_POSTINGS = 40
MAX_DETAILS = 15


def parse_board(url: str) -> tuple[str, str, str] | None:
    """Return (host, tenant, site) for a public Workday careers URL, or None."""
    m = WORKDAY_URL.match(url.strip())
    if not m:
        return None
    host = m.group("host").lower()
    tenant = host.split(".")[0]
    site = m.group("site")
    return host, tenant, site


def run(source: dict[str, Any], client: httpx.Client | None = None) -> Batch:
    raw_url = str(source.get("url") or source.get("board_url") or "")
    parsed = parse_board(raw_url)
    if not parsed:
        raise SourceError("WORKDAY_BAD_URL")
    host, tenant, site = parsed
    list_url = f"https://{host}/wday/cxs/{tenant}/{site}/jobs"
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "User-Agent": "aky-job-engine/4",
    }
    own = client is None
    web = client or httpx.Client(timeout=15, follow_redirects=False)
    try:
        r = web.post(list_url, json={"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": ""}, headers=headers)
        if r.status_code != 200:
            raise SourceError(f"HTTP_{r.status_code}")
        payload = r.json()
        rows = payload.get("jobPostings")
        if not isinstance(rows, list):
            raise SourceError("UNEXPECTED_FORMAT")

        details_fetched = 0

        def build(row: dict[str, Any]) -> Posting | None:
            nonlocal details_fetched
            title = str(row.get("title") or "").strip()
            ext_path = str(row.get("externalPath") or "").strip()
            if not title or not ext_path:
                return None
            url = f"https://{host}/{site}{ext_path}"
            location = str(row.get("locationsText") or "").strip()
            bullet_fields = row.get("bulletFields") or []
            external_id = str(bullet_fields[0] if bullet_fields else ext_path.rsplit("/", 1)[-1]).strip()
            description = ""
            published_at = None
            if details_fetched < MAX_DETAILS:
                details_fetched += 1
                try:
                    dr = web.get(
                        f"https://{host}/wday/cxs/{tenant}/{site}{ext_path}", headers={"Accept": "application/json"}
                    )
                    if dr.status_code == 200:
                        info = dr.json().get("jobPostingInfo") or {}
                        description = to_text(str(info.get("jobDescription") or ""))
                        published_at = when(info.get("startDate"))
                        if not location:
                            location = str(info.get("location") or "").strip()
                except (httpx.HTTPError, ValueError, TypeError):
                    pass
            return Posting(
                source_id=str(source.get("id") or f"workday:{tenant}"),
                external_id=external_id,
                url=url,
                apply_url=url,
                title=title,
                company=str(source.get("company") or tenant),
                location=location,
                description=description,
                published_at=published_at,
                workplace_type="remote" if "remote" in location.lower() else None,
            )

        batch = collect(rows[:MAX_POSTINGS], build, complete=len(rows) <= MAX_POSTINGS)
        batch.listed = int(payload.get("total") or len(rows))
        return batch
    except httpx.HTTPError as exc:
        raise SourceError(f"NET_{type(exc).__name__}") from exc
    finally:
        if own:
            web.close()


def is_workday_host(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return host.endswith(".myworkdayjobs.com") or host.endswith(".myworkdaysite.com")
