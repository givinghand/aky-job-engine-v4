from __future__ import annotations

import os
from typing import Any

import httpx

from ..models import Batch, Posting
from ..net import SourceError, fetch, safe_link, to_text
from ..settings import config
from .base import collect, when


def run(src: dict[str, Any], client: httpx.Client | None = None) -> Batch:
    app_id, key = os.environ.get("ADZUNA_APP_ID", ""), os.environ.get("ADZUNA_APP_KEY", "")
    if not (app_id and key):
        raise SourceError("KEY_MISSING")
    out = Batch(complete=False)  # search results are a window, never the full set

    def build(j: dict[str, Any]) -> Posting:
        url = safe_link(j["redirect_url"])
        return Posting(
            src["id"],
            str(j["id"]),
            j["company"]["display_name"],
            to_text(j["title"]),
            url,
            url,
            (j.get("location") or {}).get("display_name") or "",
            to_text(j.get("description")),
            None,
            when(j.get("created")),
        )

    for query in config("search_profiles")["queries"]:
        params = {"app_id": app_id, "app_key": key, "what_phrase": query, "results_per_page": 50, "max_days_old": 7}
        body = fetch(f"https://api.adzuna.com/v1/api/jobs/{src['token']}/search/1", params, client).json()
        part = collect(body.get("results"), build, complete=False)
        out.postings += part.postings
        out.skipped += part.skipped
    return out
