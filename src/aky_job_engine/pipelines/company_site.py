"""Finds a company's own website and the application mailbox published on it.

An address counts only when it stands on the company's own pages. None is ever built from a pattern."""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from urllib.parse import unquote, urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from .discover import key

AGENT = "Mozilla/5.0 (compatible; job-engine/1.0)"
LEGAL = set(
    "a s as ltd sti inc llc plc co corp the ve and anonim limited sirketi sirket sanayi ticaret san tic turkiye turkey dis ic".split()
)
SECTOR = set(
    "insaat ins yapi yapim taahhut taah muteahhitlik gayrimenkul gelistirme enerji endustrisi endustri muhendislik muhendis mimarlik "
    "yonetim turizm yatirimciligi yatirim toplu konut holding grup grubu group construction global international elemanlari proje".split()
)
TRADE = re.compile(r"in[sş]aat|yap[ıi]|construction|holding|taahh[uü]t|m[uü]hendislik|engineering|project|proje", re.I)
PARKED = re.compile(r"domain (is )?for sale|buy this domain|satılık (alan ad|domain)|sedoparking|parkingcrew", re.I)
PAGES = re.compile(
    r"kariyer|career|insan-?_?kaynak|human|\bhr\b|\bik\b|iletisim|ileti%C5%9Fim|iletişim|contact|kvkk|basvuru|başvuru",
    re.I,
)
DESK = re.compile(
    r"^(hr|ik|cv|jobs?|careers?|kariyer|recruit\w*|recruiting|talent\w*|insan\.?kaynaklari|humanresources|basvuru|isbasvuru|personel)([._-]|\d|$|@)",
    re.I,
)
ADDRESS = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
MAX_PAGES = 8


@dataclass
class Site:
    domain: str = ""
    desk: list[str] = field(default_factory=list)  # published application or HR mailboxes
    general: list[str] = field(default_factory=list)  # info@ and the like
    pages: dict[str, str] = field(default_factory=dict)  # address -> page it stands on


def core(company: str) -> list[str]:
    words = [w for w in key(company).split() if w not in LEGAL]
    return [w for w in words if w not in SECTOR] or words


def domains(company: str) -> list[str]:
    words = [w for w in key(company).split() if w not in LEGAL]
    own = core(company)
    names = ["".join(words), "".join(words[: len(own) + 1]), "".join(own)]
    names += ["".join(own) + x for x in ("insaat", "yapi", "grup", "holding", "group", "construction")]
    names = [n for n in dict.fromkeys(names) if 3 <= len(n) <= 40][:9]
    return [n + end for n in names for end in (".com.tr", ".com")]


def _text(page: str) -> str:
    return html.unescape(re.sub(r"<(script|style)\b.*?</\1>", " ", page, flags=re.S | re.I))


def _get(client: httpx.Client, url: str) -> httpx.Response | None:
    try:
        r = client.get(url)
    except (httpx.HTTPError, httpx.InvalidURL, UnicodeError, ValueError):
        return None
    return r if r.status_code == 200 and "html" in r.headers.get("content-type", "") else None


def is_theirs(page: str, company: str, host: str) -> bool:
    """The site has to carry the company's own name in its title or legal line, and talk about its trade."""
    text = key(re.sub(r"<[^>]+>", " ", _text(page)))
    title = key(" ".join(re.findall(r"<title[^>]*>(.*?)</title>", page, re.S | re.I)))
    own = core(company)
    if PARKED.search(page) or not TRADE.search(page):
        return False
    words = [w for w in key(company).split() if w not in LEGAL]
    phrase = " ".join(words[: len(own) + 1])
    if " " in phrase and f" {phrase} " in f" {text} ":
        return True
    # A short single word ("Hill", "WAM") names too many companies to be trusted without its second word.
    return len("".join(own)) >= 5 and all(w in title.split() for w in own)


EXCLUDED_LOCAL = re.compile(
    r"^(no[-_.]?reply|do[-_.]?not[-_.]?reply|privacy|gdpr|kvkk|dpo|dataprotection|accessibility|"
    r"accommodations?|inclusive|support|helpdesk|customerservice|customer[-_.]?service|"
    r"press|media|pr|abuse|postmaster|webmaster|security|legal|billing|invoice)([._-]|\d|$)",
    re.I,
)


def addresses(page: str, host: str) -> set[str]:
    raw = unquote(_text(page))
    raw = re.sub(r"\s*(\[at\]|\(at\)|\[@\]|\(@\))\s*", "@", raw, flags=re.I)
    base = host.removeprefix("www.").split(".")[0]
    return {
        a.strip(".").lower()
        for a in ADDRESS.findall(raw)
        if base in a.split("@")[1].lower()
        and not EXCLUDED_LOCAL.search(a.split("@")[0])
        and not re.search(r"\.(png|jpe?g|svg|webp|gif)$", a, re.I)
    }


def look(company: str, client: httpx.Client, known: str = "") -> Site:
    first = None
    for d in [known] if known else domains(company):
        first = _get(client, f"https://{d}/") or _get(client, f"https://www.{d}/")
        if first and (known or is_theirs(first.text, company, str(first.url.host))):
            break
        first = None
    if not first:
        return Site()
    host = str(first.url.host)
    out = Site(host.removeprefix("www."))
    robots = RobotFileParser()
    try:
        r = client.get(f"https://{host}/robots.txt")
        robots.parse(r.text.splitlines() if r.status_code == 200 else [])
    except httpx.HTTPError:
        robots.parse([])
    todo = [str(first.url)]
    seen: set[str] = set()
    page: httpx.Response | None = first
    while todo and len(seen) < MAX_PAGES:
        url = todo.pop(0)
        if url in seen or not robots.can_fetch(AGENT, url):
            continue
        seen.add(url)
        page = first if url == str(first.url) else _get(client, url)
        if not page:
            continue
        for a in addresses(page.text, host):
            out.pages.setdefault(a, url)
        links = re.findall(r"<a\b[^>]*href=[\"']([^\"'#]+)[^>]*>(.*?)</a>", page.text, re.S | re.I)
        new = [urljoin(url, html.unescape(h)) for h, t in links if PAGES.search(h) or PAGES.search(html.unescape(t))]
        new = [u for u in new if urlsplit(u).hostname == host and u.startswith("http")]
        new.sort(key=lambda u: not re.search(r"kariyer|career|insan|human", u, re.I))
        todo += [u for u in dict.fromkeys(new) if u not in seen and u not in todo]
    out.desk = sorted(a for a in out.pages if DESK.match(a))
    out.general = sorted(a for a in out.pages if re.match(r"(info|bilgi|iletisim|contact|office|merkez|mail)\b", a))
    return out
