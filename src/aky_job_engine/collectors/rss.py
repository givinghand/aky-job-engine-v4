"""Generic RSS 2.0. A feed becomes usable once its host is in source_registry.allowed_hosts."""

from __future__ import annotations

from email.utils import parsedate_to_datetime
from typing import Any

import httpx
from defusedxml import ElementTree

from ..models import Batch, Posting
from ..net import SourceError, fetch, safe_link, to_text
from .base import collect


def run(src: dict[str, Any], client: httpx.Client | None = None) -> Batch:
    try:
        root = ElementTree.fromstring(fetch(src["url"], None, client).content)
    except ElementTree.ParseError:
        raise SourceError("UNEXPECTED_FORMAT") from None
    items = [{c.tag.split("}")[-1]: c.text or "" for c in item} for item in root.iter("item")]

    def build(j: dict[str, Any]) -> Posting:
        url = safe_link(j["link"])
        published = parsedate_to_datetime(j["pubDate"]) if j.get("pubDate") else None
        return Posting(
            src["id"],
            j.get("guid") or url,
            src["company"],
            to_text(j["title"]),
            url,
            url,
            j.get("location", ""),
            to_text(j.get("description")),
            None,
            published,
        )

    return collect(items, build, complete=False)
