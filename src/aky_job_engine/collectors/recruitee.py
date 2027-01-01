"""Recruitee Careers Site API: public, documented, lists the published offers of one company."""

from __future__ import annotations

from typing import Any

import httpx

from ..models import Batch, Posting
from ..net import fetch, safe_link, to_text
from .base import collect, when


def run(src: dict[str, Any], client: httpx.Client | None = None) -> Batch:
    body = fetch(f"https://{src['token'].lower()}.recruitee.com/api/offers/", None, client).json()

    def build(j: dict[str, Any]) -> Posting:
        url = safe_link(j["careers_url"])
        place = [j.get("city"), j.get("country")]
        return Posting(
            src["id"],
            str(j["id"]),
            src["company"],
            j["title"].strip(),
            url,
            safe_link(j.get("careers_apply_url") or url),
            ", ".join(p for p in place if p) or j.get("location") or "",
            to_text("\n".join(j.get(k) or "" for k in ("description", "requirements"))),
            "remote" if j.get("remote") else "hybrid" if j.get("hybrid") else None,
            when(str(j.get("published_at") or "").replace(" UTC", "+00:00")),
        )

    return collect(body.get("offers"), build)
