from __future__ import annotations

from typing import Any

import httpx

from ..models import Batch, Posting
from ..net import fetch, safe_link, to_text
from .base import collect, when


def run(src: dict[str, Any], client: httpx.Client | None = None) -> Batch:
    body = fetch(f"https://boards-api.greenhouse.io/v1/boards/{src['token']}/jobs", {"content": "true"}, client).json()

    def build(j: dict[str, Any]) -> Posting:
        url = safe_link(j["absolute_url"])
        return Posting(
            src["id"],
            str(j["id"]),
            src["company"],
            j["title"].strip(),
            url,
            url,
            (j.get("location") or {}).get("name") or "",
            to_text(j.get("content")),
            None,
            when(j.get("first_published")),
            when(j.get("updated_at")),
            str(j.get("requisition_id") or "").strip() or None,
        )

    return collect(body.get("jobs"), build)
