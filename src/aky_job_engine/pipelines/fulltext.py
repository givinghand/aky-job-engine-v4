"""Alert e-mails carry title, company and place only. The full text often stands on the company's own public job board.

Only documented public list APIs are asked, a company at most once a week. LinkedIn and kariyer.net are not opened."""

from __future__ import annotations

import re

import httpx

from ..collectors import COLLECTORS
from ..collectors.base import Collector
from ..database import Conn, audit
from ..log import error_code, log
from ..models import Posting
from ..net import SourceError
from .classify import FULL_TEXT as MIN_TEXT
from .classify import in_istanbul, prefilter
from .discover import digest, key

BOARDS = ("greenhouse", "lever", "ashby", "smartrecruiters")
FILLER = {
    "a",
    "s",
    "as",
    "ltd",
    "sti",
    "inc",
    "llc",
    "plc",
    "co",
    "corp",
    "group",
    "grup",
    "holding",
    "the",
    "ve",
    "and",
}
FILLER |= {"anonim", "limited", "sirketi", "sirket", "sanayi", "ticaret", "san", "tic", "turkiye", "turkey"}


def tokens(company: str) -> list[str]:
    """Board names a company is likely to use. A wrong guess finds nothing or fails the title check below."""
    words = key(company).split()
    core = [w for w in words if w not in FILLER] or words
    return list(dict.fromkeys(x for x in ("".join(core), "-".join(core), "".join(words)) if len(x) >= 3))[:3]


def same_job(a: str, b: str) -> bool:
    x, y = set(key(a).split()), set(key(b).split())
    return bool(x and y) and (x == y or len(x & y) / len(x | y) >= 0.8)


def find(title: str, company: str, collectors: dict[str, Collector], client: httpx.Client | None) -> Posting | None:
    for token in tokens(company):
        for board in BOARDS:
            src = {"id": f"{board}:{token}", "type": board, "token": token, "company": company, "country": "tr"}
            try:
                batch = collectors[board](src, client)
            except (SourceError, httpx.HTTPError, KeyError, ValueError, TypeError):
                continue
            for p in batch.postings:
                if same_job(p.title, title) and in_istanbul(p.location) and len(p.description) >= MIN_TEXT:
                    return p
    return None


def run(
    conn: Conn, limit: int = 8, collectors: dict[str, Collector] | None = None, client: httpx.Client | None = None
) -> dict[str, int]:
    counts = {"searched": 0, "found": 0}
    rows = conn.execute(
        """select j.id, j.title, j.location, c.legal_name as company from job_postings j join companies c on c.id = j.company_id
           where j.source_id like 'alert:%%' and j.status in ('NORMALIZED','SHORTLISTED','REVIEW_REQUIRED')
             and length(coalesce(j.description, '')) < %s
             and not exists (select 1 from audit_log a where a.entity_type = 'job_postings' and a.entity_id = j.id::text
                             and a.event_code = 'FULL_TEXT_SEARCHED' and a.occurred_at > now() - interval '7 days')
           order by j.id desc limit 50""",
        (MIN_TEXT,),
    ).fetchall()
    for r in rows:
        if counts["searched"] >= limit:
            break
        if prefilter(r["title"]) is not None or re.match(r"şirket ilanda|gizli|confidential", r["company"], re.I):
            continue
        counts["searched"] += 1
        try:
            p = find(r["title"], r["company"], collectors or COLLECTORS, client)
        except Exception as exc:  # one odd board must not stop the others
            log("fulltext", "failed", entity_id=r["id"], error_code=error_code(exc))
            p = None
        audit(conn, "job_postings", r["id"], "FULL_TEXT_SEARCHED", {"found": bool(p)})
        if p:
            counts["found"] += 1
            conn.execute(
                """update job_postings set description = %s, description_hash = %s, apply_url = %s, status = 'NORMALIZED'
                   where id = %s""",
                (p.description, digest(r["title"], r["location"], p.description), p.apply_url, r["id"]),
            )
        conn.commit()
    return counts


_NEAR = re.compile(
    r"apply|application|\bcv\b|resume|r[ée]sum[ée]|send|submit|başvur|özgeçmiş|gönder|ilet|bewerb|karriere|vacanc",
    re.I,
)
_NOT = re.compile(
    r"accommodat|disabilit|inclusive|privacy|gdpr|kvkk|data protection|unsubscribe|fraud|scam|press|media|agenc|verify|aydınlatma|test\.com|example\.com",
    re.I,
)
_DESK = re.compile(
    r"^(hr|ik|cv|jobs?|careers?|kariyer|karriere|bewerbung\w*|recruit\w*|talent\w*|vacanc\w*|insankaynaklari|basvuru|apply|application\w*)\b",
    re.I,
)


def apply_address(text: str | None) -> str | None:
    """The one address the posting itself names for applications. Two candidates or a doubtful context give none."""
    found = set()
    for m in re.finditer(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", text or ""):
        addr = m[0].rstrip(".").lower()
        if addr.startswith(("defaultuser@", "noreply@", "no-reply@", "donotreply@")):
            continue
        around = (text or "")[max(0, m.start() - 160) : m.end() + 60]
        if (_NEAR.search(around) or _DESK.search(addr)) and not _NOT.search(around):
            found.add(addr)
    return found.pop() if len(found) == 1 else None
