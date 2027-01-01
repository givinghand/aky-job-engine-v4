"""Workable's public account endpoint, the one Workable documents for building a company's own careers page."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

import httpx

from ..models import Batch, Posting
from ..net import fetch, safe_link, to_text
from .base import collect, when


def run(src: dict[str, Any], client: httpx.Client | None = None) -> Batch:
    url = f"https://www.workable.com/api/accounts/{quote(src['token'])}"
    body = fetch(url, {"details": "true"}, client).json()

    def build(j: dict[str, Any]) -> Posting:
        link = safe_link(j["url"])
        place = [j.get("city"), j.get("state"), j.get("country")]
        return Posting(
            src["id"],
            str(j["shortcode"]),
            src["company"],
            j["title"].strip(),
            link,
            safe_link(j.get("application_url") or link),
            ", ".join(p for p in place if p),
            to_text(j.get("description")),
            "remote" if j.get("telecommuting") else None,
            when(j.get("published_on")),
        )

    return collect(body.get("jobs"), build)
