"""Links in job-alert e-mails. Known job-board links name a board to add; everything else is quarantined.

LinkedIn, Indeed and similar pages are never opened by the engine."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

import httpx

from ..models import Posting

_BOARDS = {
    "jobs.lever.co": "lever",
    "jobs.eu.lever.co": "lever",
    "jobs.ashbyhq.com": "ashby",
    "boards.greenhouse.io": "greenhouse",
    "job-boards.greenhouse.io": "greenhouse",
    "job-boards.eu.greenhouse.io": "greenhouse",
}


@dataclass(frozen=True)
class AlertLink:
    kind: str  # provider name or UNKNOWN_SOURCE
    token: str
    host: str


def extract(body: str) -> list[AlertLink]:
    found: dict[AlertLink, None] = {}
    for raw in re.findall(r"https://[^\s\"'<>)\]]+", body):
        parts = urlsplit(raw)
        host = (parts.hostname or "").lower()
        path = [p for p in parts.path.split("/") if p]
        token = unquote(path[0]) if path else ""
        if host in _BOARDS and re.fullmatch(r"[\w .-]{1,80}", token):
            found[AlertLink(_BOARDS[host], token, host)] = None
        elif re.search(r"job|career|kariyer|position|vacanc", raw, re.I):
            found[AlertLink("UNKNOWN_SOURCE", "", host)] = None
    return list(found)


# Host, path pattern, source id, clean link. Tracking parameters and redirects are dropped, nothing is opened.
_JOBS = (
    (
        "linkedin.com",
        re.compile(r"/jobs/view/(?:([^/?#]*?)-)?(\d{6,})"),
        "alert:linkedin",
        "https://www.linkedin.com/jobs/view/{id}",
    ),
    (
        "kariyer.net",
        re.compile(r"/is-ilani/([\w%-]+?)-(\d{4,})(?![\w-])"),
        "alert:kariyer.net",
        "https://www.kariyer.net/is-ilani/{slug}-{id}",
    ),
    (
        "indeed.com",
        re.compile(r"/(?:rc/clk|viewjob|pagead/clk)()[^#]*?[?&]jk=([0-9a-f]{16})"),
        "alert:indeed",
        "https://tr.indeed.com/viewjob?jk={id}",
    ),
    (
        "glassdoor.com",
        re.compile(r"/(?:partner/jobListing\.htm|job-listing/)()[^#]*?[?&](?:jobListingId|jl)=(\d{6,})"),
        "alert:glassdoor",
        "https://www.glassdoor.com/job-listing/?jl={id}",
    ),
)
_BUTTON = re.compile(
    r"(view|see|show|apply|easy apply|details?|başvur\w*|hemen başvur|ilan[ıi]? (gör\w*|incele)|incele|detay\w*|i̇ncele)\b.{0,20}",
    re.I,
)


def job_ref(url: str) -> tuple[str, str, str, str] | None:
    """(source id, posting id, clean link, words in the link) of a LinkedIn or kariyer.net posting link."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https":
        return None
    for domain, pattern, source, clean in _JOBS:
        if (host == domain or host.endswith("." + domain)) and (
            m := pattern.search(f"{parts.path}?{parts.query}" if parts.query else parts.path)
        ):
            slug = m[1] or ""
            return source, m[2], clean.format(id=m[2], slug=slug), unquote(slug).replace("-", " ").strip()
    return None


_WRAPPED = "link.kariyer.net"
_LEAVE = re.compile(
    r"abonelik|ayr[ıi]l|iptal|unsubscribe|ayar|tercih|gizlilik|kvkk|profil|şifre|hesab|destek|yardım|uygulama", re.I
)


def unwrap(links: list[tuple[str, str]], wanted: Callable[[str], bool], client: httpx.Client) -> list[tuple[str, str]]:
    """kariyer.net hides posting links behind its own mail redirect. Only the redirect's answer is read, no page is
    opened, and only for links whose visible text is a fitting job title or a "see posting" button."""
    out, asked = [], 0
    for url, label in links:
        text = " ".join(label.split())
        if urlsplit(url).hostname != _WRAPPED or not text or _LEAVE.search(text) or asked >= 60:
            out.append((url, label))
            continue
        if not (_BUTTON.fullmatch(text) or wanted(label.strip().splitlines()[0])):
            continue
        asked += 1
        target = url
        for _ in range(3):
            if urlsplit(target).scheme != "https" or urlsplit(target).hostname != _WRAPPED:
                break
            try:
                target = client.get(target, follow_redirects=False).headers.get("location") or ""
            except httpx.HTTPError:
                target = ""
        out.append((target if job_ref(target) else url, label))
    return out


def postings(links: list[tuple[str, str]], text: str) -> list[Posting]:
    """Postings named in one alert e-mail. It carries only title, company and place, so a person reviews each one."""
    groups: dict[tuple[str, str], list[str]] = {}
    refs: dict[tuple[str, str], tuple[str, str]] = {}
    for url, label in links:
        ref = job_ref(url)
        if ref:
            key = (ref[0], ref[1])
            refs.setdefault(key, (ref[2], ref[3]))
            groups.setdefault(key, []).extend(x.strip() for x in label.splitlines() if x.strip())
    body = [x.strip() for x in text.splitlines() if x.strip()]
    out = []
    for key, labels in groups.items():
        url, slug = refs[key]
        words = [x for x in labels if not _BUTTON.fullmatch(x) and not x.startswith("http")]
        title = words[0] if words else slug.title()
        if not title:
            continue
        # "Company · Istanbul, Türkiye" stands in the same link or on the line below the title.
        near = words[1:]
        if title in body:
            at = body.index(title)
            near += body[at + 1 : at + 3]
        line = next((x for x in near if " · " in x), "")
        company, _, place = line.partition(" · ")
        name = company.strip() or f"Şirket ilanda ({key[0].removeprefix('alert:')})"
        out.append(Posting(key[0], key[1], name[:120], title[:200], url, url, place.strip()[:120]))
    return out
