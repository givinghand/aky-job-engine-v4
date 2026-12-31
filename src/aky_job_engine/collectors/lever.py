from __future__ import annotations

from typing import Any

import httpx

from ..models import Batch, Posting
from ..net import fetch, safe_link, to_text
from .base import collect, when


def run(src: dict[str, Any], client: httpx.Client | None = None) -> Batch:
    host = "api.eu.lever.co" if src.get("region") == "eu" else "api.lever.co"
    rows = fetch(f"https://{host}/v0/postings/{src['token']}", {"mode": "json"}, client).json()

    def build(j: dict[str, Any]) -> Posting:
        cat = j.get("categories") or {}
        places = cat.get("allLocations") or [cat.get("location") or ""]
        parts = [j.get("descriptionPlain") or to_text(j.get("description"))]
        parts += [f"{x.get('text', '')}\n{to_text(x.get('content'))}" for x in j.get("lists") or []]
        parts.append(j.get("additionalPlain") or "")
        url = safe_link(j["hostedUrl"])
        return Posting(
            src["id"],
            j["id"],
            src["company"],
            j["text"].strip(),
            url,
            safe_link(j.get("applyUrl") or url),
            " / ".join(p for p in places if p),
            to_text("\n".join(parts)),
            j.get("workplaceType"),
            when(j.get("createdAt")),
        )

    return collect(rows, build)
