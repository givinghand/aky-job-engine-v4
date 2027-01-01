"""Finds out how a company publishes its postings: careers page, applicant system, documented listing API.

A page that refuses (401, 403, 429, CAPTCHA, robots.txt) is left alone. Nothing here gives permission to submit anything."""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import unquote, urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx

AGENT = "Mozilla/5.0 (compatible; job-engine/1.0)"
MAX_PAGES = 5

# Systems with a documented, public, read-only listing API. Only these are read by a program.
OPEN: dict[str, str] = {
    "greenhouse": r"(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/(?:embed/job_board(?:/js)?\?for=)?(?!embed)([\w-]+)",
    "lever": r"jobs\.(?:eu\.)?lever\.co/([\w.-]+)",
    "ashby": r"jobs\.ashbyhq\.com/([\w.%-]+)",
    "smartrecruiters": r"(?:careers|jobs)\.smartrecruiters\.com/(?!oneclick)([\w-]+)",
    "workable": r"apply\.workable\.com/(?!api\b)([\w-]+)",
    "recruitee": r"([\w-]+)\.recruitee\.com",
    "personio": r"([\w-]+)\.jobs\.personio\.(?:de|com)",
}
# Recognised, but without a documented public listing API: a person looks there.
CLOSED: dict[str, str] = {
    "workday": r"myworkdayjobs\.com|myworkdaysite\.com",
    "successfactors": r"successfactors\.(?:com|eu)|rmkcdn\.|sapsf\.(?:com|eu)",
    "oracle": r"oraclecloud\.com/hcmUI",
    "taleo": r"taleo\.net",
    "icims": r"icims\.com",
    "avature": r"avature\.net",
    "eightfold": r"eightfold\.ai",
    "phenom": r"phenompeople\.com|phenom\.com",
    "radancy": r"talentbrew\.com|radancy",
    "teamtailor": r"teamtailor(?:-cdn)?\.com",
    "jobvite": r"jobvite\.com",
    "softgarden": r"softgarden\.(?:io|de)",
    "umantis": r"umantis\.com",
    "rexx": r"rexx-(?:systems|recruitment)\.com",
    "dvinci": r"dvinci(?:-hr|-easy)?\.com",
    "cornerstone": r"csod\.com",
    "bamboohr": r"bamboohr\.com",
    "breezy": r"breezy\.hr",
    "cegid": r"talentsoft\.com|cegid\.cloud",
    "peoplise": r"peoplise\.com",
    "hrpeak": r"hrpeak\.com",
    "kariyer.net": r"kariyer\.net/(?:firma-profil|is-ilan)",
}
RESERVED = {
    "www",
    "api",
    "embed",
    "jobs",
    "careers",
    "support",
    "help",
    "app",
    "static",
    "assets",
    "cdn",
    "docs",
    "j",
    "my-applications",
}
CAREER = re.compile(
    r"career|karri?ere?|kariyer|\bjobs?\b|vacanc|join[- ]us|work[- ]with|lavora|empleo|recruit|insan kaynak", re.I
)
JOBS = re.compile(
    r"search jobs|job search|open (?:positions|jobs|roles)|openings|vacanc|current (?:jobs|opportunit)|view (?:all )?jobs|all jobs|"
    r"job (?:offers|listings|board|portal|market)|stellen|offres|açık pozisyon|iş ilan|posizioni|ofertas",
    re.I,
)  # fmt: skip
WALL = re.compile(
    r"<title>\s*(?:just a moment|access denied|attention required|pardon our interruption|request rejected|robot check)|"
    r"captcha-delivery\.com|_Incapsula_Resource|px-captcha|cf-chl-",
    re.I,
)
TERMS = re.compile(r"terms|conditions|legal|impressum|imprint|kullanım (?:koşul|şart)|yasal", re.I)


@dataclass
class Source:
    page_status: str = "ERROR"  # OK | ERROR | POLICY_BLOCKED | MISSING
    reason: str = ""
    careers_url: str = ""
    jobs_url: str = ""
    terms_url: str = ""
    chain: list[str] = field(default_factory=list)
    systems: dict[str, str] = field(default_factory=dict)  # name -> board name, "" when there is none
    pages: list[str] = field(default_factory=list)
    boards: list[str] = field(default_factory=list)  # links that lead to an applicant system


class Refused(RuntimeError):
    """The site said no. The caller stops asking this company."""


def detect(text: str) -> dict[str, str]:
    """Applicant systems a page links to or embeds."""
    raw = unquote(html.unescape(text)).replace("\\/", "/")
    out: dict[str, str] = {}
    for name, rx in OPEN.items():
        for m in re.finditer(rx, raw, re.I):
            if m[1].lower() not in RESERVED and len(m[1]) > 2:
                out.setdefault(name, m[1])
                break
    for name, rx in CLOSED.items():
        if re.search(rx, raw, re.I):
            out[name] = ""
    return out


def links(page: str, base: str) -> list[tuple[str, str]]:
    found = []
    for m in re.finditer(r"<a\b[^>]*?href=[\"']([^\"'#]+)[^>]*>(.*?)</a>", page, re.S | re.I):
        try:
            url = urljoin(base, html.unescape(m[1].strip()))
            if urlsplit(url).scheme == "https" and urlsplit(url).hostname:
                found.append((url, " ".join(re.sub(r"<[^>]+>", " ", html.unescape(m[2])).split())))
        except ValueError:
            continue
    return found


def family(host: str) -> str:
    """Name part of a host, so that careers.acme.com and acme.com.tr belong together."""
    parts = [
        p
        for p in host.lower().split(".")
        if p not in {"www", "com", "co", "net", "org", "tr", "de", "uk", "group", "careers", "career", "jobs"}
    ]
    return max(parts[-2:] or [host], key=len)


class Reader:
    def __init__(self, client: httpx.Client) -> None:
        self.client = client
        self.robots: dict[str, RobotFileParser] = {}

    def allowed(self, url: str) -> bool:
        host = urlsplit(url).netloc
        if host not in self.robots:
            rules = RobotFileParser()
            try:
                r = self.client.get(f"https://{host}/robots.txt")
                if r.status_code in (401, 403):
                    rules.disallow_all = True  # type: ignore[attr-defined]
                rules.parse(r.text.splitlines() if r.status_code == 200 and "<html" not in r.text[:500].lower() else [])
            except httpx.HTTPError:
                rules.parse([])
            self.robots[host] = rules
        return self.robots[host].can_fetch(AGENT, url)

    def get(self, url: str) -> httpx.Response:
        if not self.allowed(url):
            raise Refused("ROBOTS_TXT")
        r = self.client.get(url)
        if r.status_code in (401, 403, 429):
            raise Refused(f"HTTP_{r.status_code}")
        if WALL.search(r.text[:200_000]):
            raise Refused("BOT_CHECK")
        r.raise_for_status()
        return r


def read(entry: str, client: httpx.Client, evidence: tuple[str, ...] = ()) -> Source:
    """The entry from the register; if it is missing or gone, the front page of the same official website."""
    out = _walk(entry, client) if entry else Source("MISSING", "NO_OFFICIAL_ENTRY")
    if out.page_status not in ("MISSING", "ERROR"):
        return out
    hosts = [urlsplit(u).hostname for u in (entry, *evidence) if u]
    for host in dict.fromkeys(h for h in hosts if h and not h.startswith(("investors.", "careers."))):
        again = _walk(f"https://{host}/", client)
        if again.page_status in ("OK", "POLICY_BLOCKED"):
            again.reason = again.reason or f"ENTRY_{out.reason}_FRONT_PAGE_USED"
            return again
    return out


def _walk(entry: str, client: httpx.Client) -> Source:
    out, reader = Source(), Reader(client)
    todo, seen = [entry], set[str]()
    own = family(urlsplit(entry).hostname or "")
    while todo and len(seen) < MAX_PAGES:
        url = todo.pop(0)
        if url in seen:
            continue
        seen.add(url)
        try:
            r = reader.get(url)
        except Refused as exc:
            if not out.pages:
                out.page_status, out.reason = "POLICY_BLOCKED", str(exc)
                return out
            out.reason = str(exc)
            break
        except httpx.HTTPStatusError as exc:
            out.reason = out.reason or f"HTTP_{exc.response.status_code}"
            continue
        except (httpx.HTTPError, httpx.InvalidURL, UnicodeError) as exc:
            out.reason = out.reason or type(exc).__name__.upper()
            continue
        final = str(r.url)
        if not out.pages:
            out.chain = [*(str(h.url) for h in r.history), final]
        out.pages.append(final)
        out.page_status = "OK"
        out.systems = detect(f"{final} {r.text}") | out.systems
        near = [(u, t) for u, t in links(r.text, final) if not re.search(r"\.(pdf|jpe?g|png|zip)$", u, re.I)]
        if not out.careers_url and CAREER.search(final):
            out.careers_url = final
        out.boards += [u for u, _ in near if detect(u) and u not in out.boards][:3]
        if detect(final) and final not in out.boards:
            out.boards.insert(0, final)
        for u, t in near:
            mine = own in (urlsplit(u).hostname or "") or bool(detect(u))
            if mine and not out.jobs_url and JOBS.search(t):
                out.jobs_url = u
            if mine and not out.terms_url and TERMS.search(t):
                out.terms_url = u
        more = [
            u
            for u, t in near
            if own in (urlsplit(u).hostname or "") and (CAREER.search(urlsplit(u).path) or CAREER.search(t))
        ]
        more.sort(key=lambda u: u != out.jobs_url)
        todo += [u for u in dict.fromkeys(more) if u not in seen and u not in todo]
    if out.page_status == "OK":
        out.reason = "" if out.careers_url or out.systems else "NO_CAREERS_PAGE_FOUND"
    return out


def listing(name: str, token: str, client: httpx.Client) -> list[tuple[str, str]] | None:
    """(title, place) of every posting the documented API lists. None: no answer."""
    from ..collectors import COLLECTORS
    from ..net import SourceError

    src: dict[str, Any] = {"id": "check", "token": token, "company": "-"}
    try:
        batch = COLLECTORS[name](src, client)
    except (SourceError, httpx.HTTPError, KeyError, ValueError, TypeError):
        return None
    return [(p.title, p.location) for p in batch.postings]
