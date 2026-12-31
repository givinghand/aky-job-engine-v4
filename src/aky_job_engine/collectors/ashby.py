from __future__ import annotations

from typing import Any
from urllib.parse import quote

import httpx

from ..models import Batch, Posting
from ..net import fetch, safe_link, to_text
from .base import collect, when


def run(src: dict[str, Any], client: httpx.Client | None = None) -> Batch:
    body = fetch(f"https://api.ashbyhq.com/posting-api/job-board/{quote(src['token'])}", None, client).json()

    def build(j: dict[str, Any]) -> Posting | None:
        if j.get("isListed") is False:
            return None
        places = [j.get("location") or ""] + [x.get("location") or "" for x in j.get("secondaryLocations") or []]
        url = safe_link(j["jobUrl"])
        return Posting(
            src["id"],
            j["id"],
            src["company"],
            j["title"].strip(),
            url,
            safe_link(j.get("applyUrl") or url),
            " / ".join(p for p in places if p),
            to_text(j.get("descriptionPlain") or j.get("descriptionHtml")),
            j.get("workplaceType") or ("remote" if j.get("isRemote") else None),
            when(j.get("publishedAt")),
        )

    return collect(body.get("jobs"), build)
