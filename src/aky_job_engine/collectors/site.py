"""A company's own careers site, whatever system runs it: its sitemap names the job pages, and a job page describes
itself as schema.org JobPosting, which sites publish so that programs can read it. robots.txt is obeyed.

Only pages whose address carries a fitting job title are opened, a few per run; a page already stored is not opened again."""

from __future__ import annotations

import hashlib
import html
import json
import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import unquote, urlsplit

import httpx
from defusedxml import ElementTree

from ..models import Batch, Posting
from ..net import SourceError, to_text
from ..pipelines.career_source import links
from .base import when
from .web import Web, public

MAX_SITEMAPS = 8
MAX_DETAILS = 25
JOB_PATH = re.compile(r"/(jobs?|vacanc\w*|vacature\w*|stellen\w*|positions?|openings?|is-ilan\w*|requisitions?|jobdetail\w*)/[^/?]", re.I)  # fmt: skip
HOME = re.compile(r"istanbul|turkiye|turkey|t%C3%BCrkiye|türkiye", re.I)


def job_urls(web: Web, start: str) -> tuple[list[str], bool, str]:
    """(addresses of job pages on this host, whether every list was read, the last refusal met)."""
    host = urlsplit(start).netloc
    root = f"https://{host}"
    queue, named = [], []
    try:
        robots = web.client.get(f"{root}/robots.txt")
        if robots.status_code == 200:
            named = re.findall(r"(?im)^\s*sitemap:\s*(https://\S+)", robots.text)
    except httpx.HTTPError:
        pass
    queue = [
        u for u in dict.fromkeys([*named, f"{start.split('?')[0].rstrip('/')}/siteMap.xml", f"{root}/sitemap.xml"])
    ]
    found: dict[str, None] = {}
    seen: set[str] = set()
    complete, refusal = True, ""
    while queue:
        url = queue.pop(0)
        if url in seen or urlsplit(url).netloc != host:
            continue
        if len(seen) >= MAX_SITEMAPS:
            complete = False
            break
        seen.add(url)
        try:
            tree = ElementTree.fromstring(web.get(url).content)
        except SourceError as exc:
            if str(exc) != "HTTP_404":
                refusal, complete = str(exc), False
            continue
        except (ElementTree.ParseError, ValueError):
            continue
        index = tree.tag.split("}")[-1] == "sitemapindex"
        for node in tree.iter():
            if node.tag.split("}")[-1] not in ("loc", "link") or not (node.text or "").strip().startswith("https://"):
                continue
            target = node.text.strip()  # type: ignore[union-attr]
            if index:
                queue.append(target)
            elif urlsplit(target).netloc == host and JOB_PATH.search(urlsplit(target).path):
                found[target] = None
    # A site without a sitemap may still link its openings from the page itself. Such a list is never complete.
    if not found:
        try:
            page = web.get(start)
        except SourceError as exc:
            return [], False, str(exc)
        for target, _ in links(page.text, str(page.url)):
            if urlsplit(target).netloc == urlsplit(str(page.url)).netloc and JOB_PATH.search(urlsplit(target).path):
                found[target] = None
        complete = False
    return list(found), complete, refusal


def wanted(url: str) -> bool:
    """The words of the address name a fitting job, or the address carries no words at all."""
    from ..pipelines.classify import prefilter

    words = re.findall(r"[^\W\d_]{2,}", unquote(urlsplit(url).path))
    words = [w for w in words if w.lower() not in ("job", "jobs", "en", "us", "tr", "careers", "career", "details")]
    return len(words) < 2 or prefilter(" ".join(words)) is None


def _walk(node: Any) -> Any:
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _walk(value)
    elif isinstance(node, list):
        for value in node:
            yield from _walk(value)


def _text(value: Any) -> str:
    if isinstance(value, dict):
        value = value.get("name") or value.get("value") or ""
    return str(value or "").strip()


def _place(node: dict[str, Any]) -> str:
    out = []
    places = node.get("jobLocation") or []
    for place in places if isinstance(places, list) else [places]:
        address = place.get("address") if isinstance(place, dict) else place
        if isinstance(address, dict):
            parts = [_text(address.get(k)) for k in ("addressLocality", "addressRegion", "addressCountry")]
            out.append(", ".join(dict.fromkeys(p for p in parts if p)))
        elif address:
            out.append(str(address))
    return " / ".join(p for p in out if p)


def _microdata(page: str) -> dict[str, Any] | None:
    if "schema.org/JobPosting" not in page:
        return None

    def prop(name: str) -> str:
        m = re.search(rf"itemprop=[\"']{name}[\"'][^>]*?content=[\"']([^\"']*)", page, re.I)
        if m:
            return html.unescape(m[1])
        m = re.search(rf"<(\w+)[^>]*itemprop=[\"']{name}[\"'][^>]*>(.*?)</\1>", page, re.S | re.I)
        return m[2] if m else ""

    where = [prop(k) for k in ("addressLocality", "addressRegion", "addressCountry")]
    return {
        "title": to_text(prop("title")),
        "description": prop("description"),
        "datePosted": prop("datePosted"),
        "jobLocation": {"address": ", ".join(to_text(x) for x in where if x) or to_text(prop("jobLocation"))},
    }


def job_posting(page: str) -> dict[str, Any] | None:
    for block in re.findall(r"(?is)<script[^>]*application/ld\+json[^>]*>(.*?)</script>", page):
        try:
            tree = json.loads(block.strip(), strict=False)
        except ValueError:
            continue
        for node in _walk(tree):
            kind = node.get("@type")
            if "JobPosting" in (kind if isinstance(kind, list) else [kind]):
                return node
    return _microdata(page)


def ident(url: str) -> str:
    return hashlib.sha256(url.split("?")[0].encode()).hexdigest()[:32]


def run(src: dict[str, Any], client: httpx.Client | None = None) -> Batch:
    known: set[str] = src.get("known") or set()
    batch = Batch()
    with Web(client) as web:
        urls, complete, refusal = job_urls(web, src["token"])
        if not urls:
            raise SourceError(refusal or "NO_JOB_PAGES_LISTED")
        batch.listed, batch.complete = len(urls), complete
        batch.present = [ident(u) for u in urls if ident(u) in known]
        todo = [u for u in urls if ident(u) not in known and wanted(u)]
        todo.sort(key=lambda u: not HOME.search(u))
        details = src.get("details") or MAX_DETAILS
        batch.waiting = max(0, len(todo) - details)
        for url in todo[:details]:
            try:
                page = web.get(url)
            except SourceError as exc:
                batch.skipped += 1
                if str(exc) in ("ROBOTS_TXT", "BOT_CHECK", "HTTP_403", "HTTP_429", "HTTP_401"):
                    batch.error = str(exc)
                    break  # the site said no: ask nothing more
                continue
            batch.opened += 1
            node = job_posting(page.text)
            if not node or not _text(node.get("title")) or not public(url):
                batch.unparsed += 1
                continue
            until = when(_text(node.get("validThrough")))
            if until and until < datetime.now(UTC):
                continue
            batch.postings.append(
                Posting(
                    src["id"],
                    ident(url),
                    src["company"],
                    to_text(_text(node["title"]))[:200],
                    url,
                    url,
                    _place(node)[:200],
                    to_text(str(node.get("description") or "")),
                    "remote" if "TELECOMMUTE" in str(node.get("jobLocationType")) else None,
                    when(_text(node.get("datePosted"))),
                    requisition_id=_text(node.get("identifier"))[:80] or None,
                )
            )
    if batch.opened and batch.unparsed == batch.opened:
        batch.error = batch.error or "NO_JOBPOSTING_DATA"
    return batch
