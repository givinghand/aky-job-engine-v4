from __future__ import annotations

from typing import Any

import httpx

from ..models import Batch, Posting
from ..net import fetch, safe_link, to_text
from .base import collect, when


def run(src: dict[str, Any], client: httpx.Client | None = None) -> Batch:
    body = fetch("https://jobicy.com/api/v2/remote-jobs", {"count": 100}, client).json()

    def build(j: dict[str, Any]) -> Posting:
        url = safe_link(j["url"])
        return Posting(
            src["id"],
            str(j["id"]),
            j["companyName"],
            to_text(j["jobTitle"]),
            url,
            url,
            f"Remote / {j.get('jobGeo') or 'Anywhere'}",
            to_text(j.get("jobDescription") or j.get("jobExcerpt")),
            "remote",
            when(j.get("pubDate")),
        )

    return collect(body.get("jobs"), build, complete=False)
