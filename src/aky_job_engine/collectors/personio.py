"""Personio XML job feed: public, documented, one file per company."""

from __future__ import annotations

from typing import Any

import httpx
from defusedxml import ElementTree

from ..models import Batch, Posting
from ..net import SourceError, fetch, to_text
from .base import collect, when


def run(src: dict[str, Any], client: httpx.Client | None = None) -> Batch:
    host = f"{src['token'].lower()}.jobs.personio.{src.get('region') or 'de'}"
    try:
        root = ElementTree.fromstring(fetch(f"https://{host}/xml", {"language": "en"}, client).content)
    except ElementTree.ParseError:
        raise SourceError("UNEXPECTED_FORMAT") from None
    if root.tag != "workzag-jobs":
        raise SourceError("UNEXPECTED_FORMAT")

    def build(j: Any) -> Posting:
        ident = j.findtext("id").strip()
        url = f"https://{host}/job/{ident}"
        text = "\n".join(f"{d.findtext('name') or ''}\n{d.findtext('value') or ''}" for d in j.iter("jobDescription"))
        return Posting(
            src["id"],
            ident,
            src["company"],
            j.findtext("name").strip(),
            url,
            url,
            j.findtext("office") or "",
            to_text(text),
            None,
            when(j.findtext("createdAt")),
        )

    return collect(root.findall("position"), build)
