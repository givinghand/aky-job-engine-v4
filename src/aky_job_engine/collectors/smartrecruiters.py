"""SmartRecruiters Posting API: public, documented, read-only. One list call, then one detail call per relevant title."""

from __future__ import annotations

from typing import Any

import httpx

from ..models import Batch, Posting
from ..net import fetch, safe_link, to_text
from .base import collect, when

PAGE = 100
MAX_PAGES = 5
COUNTRY = {"tr": "Türkiye"}


def run(src: dict[str, Any], client: httpx.Client | None = None) -> Batch:
    from ..pipelines.classify import prefilter

    base = f"https://api.smartrecruiters.com/v1/companies/{src['token']}/postings"
    rows: list[dict[str, Any]] = []
    total = 0
    for page in range(MAX_PAGES):
        params: dict[str, Any] = {"limit": PAGE, "offset": page * PAGE}
        if src.get("country"):
            params["country"] = src["country"]
        body = fetch(base, params, client).json()
        total = int(body["totalFound"])
        rows += body["content"]
        if len(rows) >= total or not body["content"]:
            break

    def build(j: dict[str, Any]) -> Posting:
        title, text = to_text(j["name"]), ""
        url = f"https://jobs.smartrecruiters.com/{src['token']}/{j['id']}"
        if prefilter(title) is None:
            detail = fetch(f"{base}/{j['id']}", None, client).json()
            sections = (detail.get("jobAd") or {}).get("sections") or {}
            order = ("jobDescription", "qualifications", "additionalInformation", "companyDescription")
            text = to_text("\n".join((sections.get(k) or {}).get("text") or "" for k in order))
            url = safe_link(detail.get("postingUrl") or url)
        place = j.get("location") or {}
        code = str(place.get("country") or "").lower()
        parts = [place.get("city"), place.get("region"), COUNTRY.get(code, code.upper())]
        return Posting(
            src["id"],
            str(j["id"]),
            src["company"],
            title,
            url,
            url,
            ", ".join(p for p in parts if p),
            text,
            "remote" if place.get("remote") else "hybrid" if place.get("hybrid") else None,
            when(j.get("releasedDate")),
            requisition_id=str(j.get("refNumber") or "").strip() or None,
        )

    return collect(rows, build, complete=len(rows) >= total)
