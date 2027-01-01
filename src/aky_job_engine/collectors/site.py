"""A company's own careers site, whatever system runs it: its sitemap names the job pages, and a job page describes
itself as schema.org JobPosting, which sites publish so that programs can read it. robots.txt is obeyed.

Only pages whose address carries a fitting job title are opened, a few per run; a page already stored is not opened again."""

from __future__ import annotations

import hashlib
import html
import json
import re
from datetime import UTC, datetime
from html.parser import HTMLParser
from typing import Any
from urllib.parse import unquote, urlsplit

import httpx
from defusedxml import ElementTree

from ..models import Batch, Posting
from ..net import SourceError, to_text
from ..pipelines.career_source import links
from .base import when
from .web import Web, public

MAX_SITEMAPS = 12
MAX_DETAILS = 25
JOB_PATH = re.compile(
    r"/(jobs?|vacanc\w*|vacature\w*|stellen\w*|positions?|openings?|job-openings?|careerdetail|is-ilan\w*|requisitions?|jobdetail\w*|offres?|offers?)/[^/?]"
    r"|/(careers?|karriere|kariyer|join-us|lavora-con-noi|empleo)/(?:[^/?]+/)*[^/?]*[^/?-]+-[^/?-]+-[^/?-]+",
    re.I,
)
_NON_JOB_PATH = re.compile(
    r"/(?:unsolicited-application|initiativbewerbung|vacancysearchresultpage|jobs-at-[^/]+|careers-at-[^/]+|about-us/career(?:/jobs)?|job-openings/detail)/?$",
    re.I,
)
_SITEMAP_PRIORITY = re.compile(r"(career|karriere|kariyer|job|vacanc|stelle|en[-_/]|tr[-_/]|de[-_/]|global)", re.I)
_SITEMAP_LOW_PRIORITY = re.compile(
    r"(blog|news|press|media|product|event|download|cn[-_/]|zh[-_/]|ja[-_/]|ko[-_/])", re.I
)
HOME = re.compile(r"istanbul|turkiye|turkey|t%C3%BCrkiye|türkiye", re.I)


def _is_job_detail_url(url: str, start_path: str = "") -> bool:
    parts = urlsplit(url)
    path = parts.path.rstrip("/")
    if not path or path == start_path.rstrip("/"):
        return False
    if _NON_JOB_PATH.search(parts.path) and not parts.query:  # `detail?id=7` is one job
        return False
    return bool(JOB_PATH.search(parts.path))


def _sitemap_rank(url: str) -> tuple[int, str]:
    path = urlsplit(url).path.lower()
    if _SITEMAP_LOW_PRIORITY.search(path):
        return (2, path)
    if _SITEMAP_PRIORITY.search(path):
        return (0, path)
    return (1, path)


def job_urls(web: Web, start: str) -> tuple[list[str], bool, str]:
    """(addresses of job pages on this host, whether every list was read, the last refusal met)."""
    host = urlsplit(start).netloc
    start_path = urlsplit(start).path
    root = f"https://{host}"
    named = []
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
        children: list[str] = []
        for node in tree.iter():
            if node.tag.split("}")[-1] not in ("loc", "link") or not (node.text or "").strip().startswith("https://"):
                continue
            target = node.text.strip()  # type: ignore[union-attr]
            if index:
                children.append(target)
            elif urlsplit(target).netloc == host and _is_job_detail_url(target, start_path):
                found[target] = None
        if children:
            children.sort(key=_sitemap_rank)
            queue = [c for c in children if c not in seen] + queue
    # A site without a sitemap, or whose sitemap only lists generic/sparse links, may list its real openings
    # directly on the careers/jobs start page (e.g. TYPO3/CMS job boards like Fichtner or Lödige).
    if not found or (len(found) < 10 and not any(wanted(u) for u in found)):
        try:
            page = web.get(start)
        except SourceError as exc:
            if not found:
                return [], False, str(exc)
            complete = False
        else:
            page_host = urlsplit(str(page.url)).netloc
            page_path = urlsplit(str(page.url)).path
            added = 0
            for target, _ in links(page.text, str(page.url)):
                if (
                    urlsplit(target).netloc == page_host
                    and _is_job_detail_url(target, page_path)
                    and target not in found
                ):
                    found[target] = None  # with its query: on many boards that is what names the job
                    added += 1
            if added or not found:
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


VOID = {"meta", "br", "img", "input", "link", "hr", "source", "area", "base", "col", "embed", "track", "wbr"}


# SuccessFactors career sites mark these with a class, not with itemprop.
CLASSES = {"jobdescription": "description", "jobGeoLocation": "jobGeoLocation", "jobLocation": "jobGeoLocation"}


class _Marked(HTMLParser):
    """The text of every element that names itself: itemprop="…", or SuccessFactors' class="jobdescription"."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: dict[str, str] = {}
        self.open: list[list[Any]] = []  # [name, tag, depth, pieces]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k: v or "" for k, v in attrs}
        classes = a.get("class", "").split()
        name = a.get("itemprop") or next((CLASSES[c] for c in classes if c in CLASSES), "")
        if name and a.get("content"):
            self.out.setdefault(name, a["content"])
        if tag in VOID:
            return
        for item in self.open:
            if item[1] == tag:
                item[2] += 1
            if tag in ("br", "p", "li", "div"):
                item[3].append("\n")
        if name and not a.get("content"):
            self.open.append([name, tag, 1, []])

    def handle_endtag(self, tag: str) -> None:
        for item in list(self.open):
            if item[1] == tag:
                item[2] -= 1
                if not item[2]:
                    self.open.remove(item)
                    text = "".join(item[3]).strip()
                    if text:
                        self.out.setdefault(item[0], text)

    def handle_data(self, data: str) -> None:
        for item in self.open:
            item[3].append(data)


def _spot(got: dict[str, str]) -> str:
    text = got.get("streetAddress") or got.get("jobGeoLocation") or got.get("jobLocation") or ""
    return " ".join(text.split())[:200]


def place_of(node: dict[str, Any], page: str, url: str) -> str:
    """Where the job is. Structured data often leaves it out, while the page or the address of the page still says it."""
    stated = _place(node)
    if stated:
        return stated
    reader = _Marked()
    reader.feed(page)
    if spot := _spot(reader.out):
        return spot
    return "Istanbul" if HOME.search(unquote(urlsplit(url).path)) and "stanbul" in unquote(url).lower() else ""


def _marked(page: str) -> dict[str, Any] | None:
    """Microdata, as SuccessFactors career sites write it. Without a title and a text it is not a posting."""
    if "itemprop" not in page and "jobdescription" not in page:
        return None
    reader = _Marked()
    reader.feed(page)
    got = reader.out
    heading = re.search(r"<meta[^>]+property=[\"']og:title[\"'][^>]+content=[\"']([^\"']+)", page, re.I)
    title = got.get("title") or (html.unescape(heading[1]) if heading and "jobdescription" in page else "")
    if not title or not got.get("description"):
        return None
    where = [got.get(k, "") for k in ("addressLocality", "addressRegion", "addressCountry")]
    return {
        "title": " ".join(title.split()),
        "description": got["description"],
        "datePosted": got.get("datePosted", ""),
        "jobLocation": {"address": ", ".join(x.strip() for x in where if x) or _spot(got)},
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
    return _marked(page)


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
        again: set[str] = src.get("reread") or set()  # stored without a place: read once more
        todo = [u for u in urls if (ident(u) not in known or ident(u) in again) and wanted(u)]
        todo.sort(key=lambda u: not HOME.search(u))
        details = src.get("details") or MAX_DETAILS
        batch.waiting = max(0, len(todo) - details)
        opening = todo[:details]
        batch.present = [ident(u) for u in urls if ident(u) in known and u not in opening]
        for url in opening:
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
            where = place_of(node, page.text, url)
            if not where:
                batch.placeless += 1
            batch.postings.append(
                Posting(
                    src["id"],
                    ident(url),
                    src["company"],
                    to_text(_text(node["title"]))[:200],
                    url,
                    url,
                    where[:200],
                    to_text(str(node.get("description") or "")),
                    "remote" if "TELECOMMUTE" in str(node.get("jobLocationType")) else None,
                    when(_text(node.get("datePosted"))),
                    requisition_id=_text(node.get("identifier"))[:80] or None,
                )
            )
    if batch.opened and batch.unparsed == batch.opened:
        batch.error = batch.error or "NO_JOBPOSTING_DATA"
    elif batch.listed and not batch.postings and not batch.present and batch.opened == 0:
        # A complete list without a title worth opening is a healthy answer. Anything else was not really read.
        if opening:
            batch.error = batch.error or "LISTED_DETAILS_UNREAD"
        elif not batch.complete:
            batch.error = batch.error or "NO_MATCHING_JOB_DETAILS"
    return batch
