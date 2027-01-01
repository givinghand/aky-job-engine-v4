"""Outbound HTTP for posting sources: HTTPS only, allow-listed hosts, no redirects off the list, bounded size."""

from __future__ import annotations

import html
import random
import re
import time
from typing import Any
from urllib.parse import urlsplit

import httpx

from .settings import config

MAX_BYTES = 25_000_000


class SourceError(RuntimeError):
    pass


def allowed_host(host: str) -> bool:
    reg = config("source_registry")
    # A suffix stands for "one board per company": <company>.recruitee.com and the like.
    return host in reg["allowed_hosts"] or any(
        host.endswith(s) and re.fullmatch(r"[a-z0-9-]+", host.removesuffix(s)) for s in reg.get("allowed_suffixes", [])
    )


def _back_off(attempt: int) -> None:
    time.sleep(0.5 * 2**attempt * (0.8 + random.random() * 0.4))  # noqa: S311  # nosec B311 - jitter, not a secret


def check_url(url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme != "https" or not allowed_host(parts.hostname or "") or parts.port or parts.username:
        raise SourceError("HOST_NOT_ALLOWED")
    return url


def fetch(url: str, params: dict[str, Any] | None = None, client: httpx.Client | None = None) -> httpx.Response:
    check_url(url)
    own = client or httpx.Client(timeout=30, follow_redirects=False, headers={"User-Agent": "job-engine/0.1"})
    try:
        for attempt in range(3):
            try:
                r = own.get(url, params=params)
            except httpx.TransportError as exc:
                if attempt == 2:
                    raise SourceError("NETWORK_ERROR") from exc
                _back_off(attempt)
                continue
            if r.status_code >= 500 and attempt < 2:
                _back_off(attempt)
                continue
            break
        if r.status_code != 200:
            raise SourceError(f"HTTP_{r.status_code}")
        if len(r.content) > MAX_BYTES:
            raise SourceError("RESPONSE_TOO_LARGE")
        return r
    finally:
        if client is None:
            own.close()


def safe_link(url: str | None) -> str:
    """Posting links are shown to a person, so only plain https links survive."""
    parts = urlsplit((url or "").strip())
    if parts.scheme != "https" or not parts.hostname or parts.username:
        raise SourceError("UNSAFE_POSTING_URL")
    return parts.geturl()


def to_text(raw: str | None) -> str:
    """HTML to plain text. Scripts, styles, comments and invisible characters are dropped."""
    text = raw or ""
    if "&lt;" in text and "<" not in text:
        text = html.unescape(text)
    text = re.sub(r"(?is)<(script|style|template|noscript)\b.*?</\1\s*>", " ", text)
    text = re.sub(r"(?s)<!--.*?-->", " ", text)
    text = re.sub(r"(?i)<(br|/p|/li|/h\d|/div)\b[^>]*>", "\n", text)
    text = html.unescape(re.sub(r"(?s)<[^>]*>", " ", text))
    text = re.sub(r"[\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff\x00-\x08\x0b-\x1f]", "", text)
    text = re.sub(r"[ \t\xa0]+", " ", text)
    return re.sub(r"\s*\n\s*", "\n", text).strip()[:40_000]
