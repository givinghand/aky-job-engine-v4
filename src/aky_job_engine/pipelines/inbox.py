from __future__ import annotations

import re
from collections import Counter
from urllib.parse import parse_qsl, urlsplit

import httpx

from ..adapters.gmail import Gmail, Incoming, Mail
from ..collectors.inbox_alerts import _BUTTON, _LEAVE, extract, postings, unwrap
from ..database import Conn, audit
from ..settings import Settings
from . import discover, manual
from .classify import prefilter
from .submit import record_receipt

ATS_SENDERS = (
    "greenhouse.io",
    "greenhouse-mail.io",
    "lever.co",
    "ashbyhq.com",
    "myworkday.com",
    "smartrecruiters.com",
    "icims.com",
    "kariyer.net",
)
# Only these mailboxes are searched, so account and security mails of Google or social mails of LinkedIn stay unread.
ALERT_QUERY = (
    "jobalerts-noreply@linkedin.com",
    "jobs-noreply@linkedin.com",
    "jobs-listings@linkedin.com",
    "googlealerts-noreply@google.com",
    "kariyer.net",
    "indeed.com",
    "glassdoor.com",
)
ALERT_SENDERS = ("linkedin.com", "indeed.com", "google.com", "kariyer.net", "glassdoor.com")
PLAIN = {
    "comm",
    "jobs",
    "view",
    "is-ilani",
    "is-ilanlari",
    "search",
    "feed",
    "in",
    "job",
    "e",
    "c",
    "ls",
    "click",
    "f",
    "a",
    "wf",
}
STOPPING = {"REPLY", "REJECTION", "OPT_OUT", "BOUNCE", "INTERVIEW"}


def _from(sender: str, domains: tuple[str, ...]) -> bool:
    host = sender.rsplit("@", 1)[-1]
    return any(host == d or host.endswith("." + d) for d in domains)


def fresh_text(text: str) -> str:
    """The part the person wrote, without the quoted history (which holds our own words)."""
    kept = []
    for line in text.splitlines():
        if re.match(r"\s*(On .{5,120} wrote:|-{2,}\s*Original Message|From: |.{5,120} (tarihinde|şunu yazdı))", line):
            break
        if not line.lstrip().startswith(">"):
            kept.append(line)
    return "\n".join(kept)


def classify(m: Incoming) -> str:
    text = f"{m.subject}\n{fresh_text(m.text)}".lower()
    if re.match(r"(mailer-daemon|postmaster)@", m.sender) or re.search(
        r"delivery (status notification|has failed)|address not found|undeliverable", text
    ):
        return "BOUNCE"
    if re.search(
        r"unsubscribe me|do not contact|don'?t (contact|e-?mail|write)|stop (e-?mailing|contacting)|remove me|not interested in hearing|bir daha yazma|iletişime geçmeyin",
        text,
    ):
        return "OPT_OUT"
    if m.auto or re.search(r"out of (the )?office|automatic reply|auto-?reply|otomatik yanıt", text):
        return "AUTO_REPLY"
    if re.search(
        r"unfortunately|not (be )?(moving|proceed|progress)|other candidates|position (has been|is) (filled|closed)|regret to|olumsuz|maalesef",
        text,
    ):
        return "REJECTION"
    if re.search(r"interview|schedule a (call|chat|meeting)|availability|görüşme|mülakat", text):
        return "INTERVIEW"
    return "REPLY"


def run(conn: Conn, s: Settings, mail: Mail) -> dict[str, int]:
    counts = {"processed": 0, "replies": 0, "receipts": 0, "alert_boards": 0, "alert_postings": 0}
    for m in mail.incoming():
        if conn.execute("select 1 from inbox_events where gmail_message_id = %s", (m.message_id,)).fetchone():
            continue
        o = conn.execute(
            """select o.id, o.application_id, o.contact_id, c.email_hash, a.job_id, j.url from outreach o join contacts c on c.id = o.contact_id
               join applications a on a.id = o.application_id join job_postings j on j.id = a.job_id
               where o.thread_id = %s and o.dry_run = %s order by o.id limit 1""",
            (m.thread_id, s.dry_run),
        ).fetchone()
        kind = "UNRELATED"
        if o:
            kind = classify(m)
        elif not s.dry_run and _from(m.sender, ATS_SENDERS) and _receipt(conn, m):
            kind = "APPLICATION_RECEIPT"
            counts["receipts"] += 1
        elif _from(m.sender, ALERT_SENDERS):
            kind = "JOB_ALERT"
            _open_redirects(m)
            counts["alert_boards"] += _alert(conn, m)
            counts["alert_postings"] += _postings(conn, m)
        inserted = conn.execute(
            """insert into inbox_events (gmail_message_id, thread_id, classification, related_outreach_id, dry_run) values (%s,%s,%s,%s,%s)
               on conflict (gmail_message_id) do nothing""",
            (m.message_id, m.thread_id, kind, o["id"] if o else None, s.dry_run),
        ).rowcount
        if not inserted:
            continue
        counts["processed"] += 1
        if o and kind in STOPPING:
            counts["replies"] += kind != "BOUNCE"
            # One answer from the company also ends the follow-up to the colleague; a bounce ends only its own address.
            conn.execute(
                """update outreach set state = case when state in ('OUTREACH_SENT','FOLLOWUP_DUE') and %s then 'RESPONSE_RECEIVED' else 'CLOSED' end
                   where application_id = %s and (contact_id = %s or %s) and state in ('OUTREACH_READY','OUTREACH_SENT','FOLLOWUP_DUE')""",
                (kind != "BOUNCE", o["application_id"], o["contact_id"], kind != "BOUNCE"),
            )
            if kind in ("OPT_OUT", "BOUNCE", "REJECTION"):
                conn.execute(
                    "insert into suppressions (email_hash, reason) values (%s, %s) on conflict do nothing",
                    (o["email_hash"], kind),
                )
            audit(conn, "outreach", o["id"], "INBOX_" + kind)
            if kind in ("INTERVIEW", "REPLY"):
                manual.add(
                    conn,
                    f"reply:{m.message_id}",
                    kind,
                    "A person answered your message. Read it in Gmail and reply yourself.",
                    s.dry_run,
                    1 if kind == "INTERVIEW" else 2,
                    o["job_id"],
                    o["application_id"],
                    o["url"],
                )
        conn.commit()
    conn.commit()
    return counts


def _receipt(conn: Conn, m: Incoming) -> bool:
    """Confirm a hand-made application from the portal's own e-mail, only when exactly one application fits."""
    text = f"{m.subject}\n{m.text}".lower()
    if not re.search(
        r"thank(s| you) for (applying|your application)|application (was |has been )?(received|submitted)|başvurunuz (alın|ulaş)",
        text,
    ):
        return False
    rows = conn.execute(
        """select a.id, j.title, c.legal_name from applications a join job_postings j on j.id = a.job_id join companies c on c.id = a.company_id
           where not a.dry_run and a.state in ('MANUAL_ONLY','SUBMITTED_UNVERIFIED')"""
    ).fetchall()
    fits = [r for r in rows if r["legal_name"].lower() in text]
    if len(fits) > 1:
        fits = [r for r in fits if r["title"].lower() in text]
    if len(fits) != 1:
        return False
    record_receipt(conn, fits[0]["id"], f"gmail:{m.message_id}", "PORTAL_EMAIL", "inbox")
    return True


def _open_redirects(m: Incoming) -> None:
    with httpx.Client(timeout=20) as web:
        m.links = unwrap(m.links, lambda title: prefilter(title) is None, web)


def _postings(conn: Conn, m: Incoming) -> int:
    n = 0
    for p in postings(m.links, m.text):
        known = conn.execute(
            "select 1 from job_postings where source_id = %s and external_id = %s", (p.source_id, p.external_id)
        ).fetchone()
        if not known:  # a later alert must not overwrite a text the owner added by hand
            n += discover.store(conn, p) == "new"
    return n


def read_alerts(conn: Conn, mail: Gmail) -> dict[str, int]:
    """DRY_RUN with Gmail connected: reads job alerts only. Replies stay untouched and nothing is sent."""
    discover.sync_registry(conn)
    counts = {"alert_mails": 0, "alert_postings": 0}
    for m in mail.alerts(ALERT_QUERY):
        if not _from(m.sender, ALERT_SENDERS):
            continue
        if conn.execute("select 1 from inbox_events where gmail_message_id = %s", (m.message_id,)).fetchone():
            continue
        counts["alert_mails"] += 1
        _open_redirects(m)
        counts["alert_postings"] += _postings(conn, m)
        if postings(m.links, m.text):  # a mail without a readable posting is looked at again until it leaves the window
            conn.execute(
                """insert into inbox_events (gmail_message_id, thread_id, classification, dry_run)
                   values (%s,%s,'JOB_ALERT',true) on conflict (gmail_message_id) do nothing""",
                (m.message_id, m.thread_id),
            )
        conn.commit()
    conn.commit()
    return counts


# What may be named in a public log: the alert platforms' own hosts and the fixed words of their link paths.
PLATFORMS = ("linkedin.com", "kariyer.net", "indeed.com", "glassdoor.com", "google.com")
PARAMS = {"jk", "vjk", "jl", "jobListingId", "currentJobId", "url", "q", "id", "ilanId", "jobId", "trackingId", "upn"}


def _platform(host: str) -> str:
    return host if any(host == d or host.endswith("." + d) for d in PLATFORMS) else "other-host"


def _pattern(url: str) -> str:
    p = urlsplit(url)
    path = "/".join(
        x if x in PLAIN else "{n}" if x.isdigit() else "{w-n}" if re.search(r"-\d{4,}$", x) else "{w}"
        for x in p.path.split("/")[:5]
        if x
    )
    keys = sorted({k for k, _ in parse_qsl(p.query)} & PARAMS)
    return f"{_platform(p.hostname or '')}/{path}" + (f"?{','.join(keys)}" if keys else "")


def shapes(mail: Gmail, days: int = 30) -> list[str]:
    """How alert mails are built: platform hosts, path patterns and counts. No subject, name, id or text leaves here."""
    seen: Counter[str] = Counter()
    for m in mail.alerts(ALERT_QUERY, days):
        host = _platform(m.sender.rsplit("@", 1)[-1])
        found = len(postings(m.links, m.text))
        links: Counter[str] = Counter()
        for url, label in m.links:
            lines = [x for x in label.splitlines() if x.strip()]
            mark = f" t{min(len(lines), 5)}" + ("·" if "·" in label else "")
            links[_pattern(url) + mark] += 1
        top = ", ".join(f"{k} x{n}" for k, n in links.most_common(12))
        seen[f"{host} | {found} ilan | {top}"] += 1
        if "kariyer.net" in m.sender:
            words = {
                w: len(re.findall(w, m.text, re.I))
                for w in ("ilan", "başvur", "pozisyon", "istanbul", "şifre", "kampanya")
            }
            seen[f"words {len(m.text)} chars " + " ".join(f"{k}={v}" for k, v in words.items())] += 1
            seen.update(_redirects(m))
    return [f"{n}x {line}" for line, n in seen.most_common(40)]


def _redirects(m: Incoming) -> list[str]:
    """Where the mail redirect of kariyer.net leads, as a pattern. Links that unsubscribe or change settings are not asked."""
    out = []
    with httpx.Client(timeout=6) as web:
        for url, label in m.links:
            text = " ".join(label.split())
            if urlsplit(url).hostname != "link.kariyer.net" or _LEAVE.search(text):
                continue
            kind = (
                "empty"
                if not text
                else "button"
                if _BUTTON.fullmatch(text)
                else prefilter(label.strip().splitlines()[0]) or "fits"
            )
            hops, target = [], url
            for _ in range(4):
                if urlsplit(target).hostname != "link.kariyer.net":
                    break
                try:
                    r = web.get(target, follow_redirects=False)
                except httpx.HTTPError:
                    hops.append("no-answer")
                    break
                target = r.headers.get("location") or ""
                hops.append(f"{r.status_code}>{_pattern(target) if target else '-'}")
                if not target:
                    break
            out.append(f"link {kind} {' '.join(hops) or 'not-asked'}")
    return out[:40]


def _alert(conn: Conn, m: Incoming) -> int:
    n = 0
    for link in extract(m.text):
        if link.kind == "UNKNOWN_SOURCE":
            audit(conn, "sources", link.host or "unknown", "UNKNOWN_SOURCE")
        else:  # quarantined: permitted stays false until a person adds it to source_registry.yaml
            n += conn.execute(
                "insert into sources (id, type, base_url, permitted) values (%s,%s,%s,false) on conflict do nothing",
                (f"{link.kind}:{link.token}", link.kind, link.token),
            ).rowcount
    return n
