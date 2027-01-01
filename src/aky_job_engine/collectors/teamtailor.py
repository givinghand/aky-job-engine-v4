"""Teamtailor career sites publish their jobs as RSS at /jobs.rss. The site's robots.txt is obeyed."""

from __future__ import annotations

from email.utils import parsedate_to_datetime
from typing import Any

import httpx
from defusedxml import ElementTree

from ..models import Batch, Posting
from ..net import SourceError, safe_link, to_text
from .base import collect
from .web import Web


def run(src: dict[str, Any], client: httpx.Client | None = None) -> Batch:
    with Web(client) as web:
        raw = web.get(f"https://{src['token']}/jobs.rss").content
    try:
        root = ElementTree.fromstring(raw)
    except ElementTree.ParseError:
        raise SourceError("UNEXPECTED_FORMAT") from None
    items = [{"parts": list(item)} for item in root.iter("item")]

    def build(item: dict[str, Any]) -> Posting:
        j: dict[str, str] = {}
        places: list[str] = []
        for c in item["parts"]:
            name = c.tag.split("}")[-1]
            if name == "locations":
                places += [
                    ", ".join(x.text.strip() for x in place if x.tag.split("}")[-1] in ("city", "country") and x.text)
                    for place in c
                ]
            j[name] = c.text or ""
        url = safe_link(j["link"])
        return Posting(
            src["id"],
            j.get("guid") or url,
            src["company"],
            to_text(j["title"]),
            url,
            url,
            " / ".join(p for p in places if p),
            to_text(j.get("description")),
            j.get("remoteStatus") or None,
            parsedate_to_datetime(j["pubDate"]) if j.get("pubDate") else None,
        )

    return collect(items, build)
