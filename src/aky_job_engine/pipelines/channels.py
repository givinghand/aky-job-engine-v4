"""API, BROWSER or MANUAL: the one way an application may go out. When in doubt it is MANUAL."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

from operators.core.auth import is_restricted_url

from ..adapters.portal import support
from ..database import Conn
from ..settings import config, data
from . import career_source
from .fulltext import apply_address
from .sources import ACCOUNT_SYSTEMS


def portals() -> dict[str, Any]:
    out = config("application_channels")["browser_portals"] or {}
    for host, entry in out.items():
        proven = entry.get("checked") and entry.get("automation") == "ALLOWED" and entry.get("bot_check") == "NONE"
        if (
            not proven
            or not str(entry.get("terms_url", "")).startswith("https://")
            or is_restricted_url(f"https://{host}/")
        ):
            raise RuntimeError("PORTAL_ENTRY_NOT_PROVEN")
    return out


def classify(app: dict[str, Any]) -> tuple[str, str]:
    """`app` carries description, refused, provider and apply_url."""
    if apply_address(app["description"]) and not app["refused"]:
        return "API", "ADDRESS_NAMED_IN_POSTING"
    if support(app["provider"]) == "API_SUPPORTED":
        return "API", "AUTHORISED_API"
    url = app["apply_url"] or ""
    if is_restricted_url(url):
        return "MANUAL", "PLATFORM_FORBIDS_AUTOMATION"
    if (urlsplit(url).hostname or "").lower() in portals():
        return "BROWSER", "PORTAL_CHECKED"
    if any(re.search(career_source.CLOSED[name], url, re.I) for name in ACCOUNT_SYSTEMS):
        return "MANUAL", "ACCOUNT_REQUIRED"
    if support(app["provider"]) == "ASSISTED_BROWSER":
        return "MANUAL", "BOT_CHECK_ON_FORM"
    return "MANUAL", "PORTAL_NOT_CHECKED"


def run(conn: Conn, dry_run: bool) -> dict[str, int]:
    """Classifies every application that is still open. A wall met on the way (GATE_) stays."""
    counts = {"api": 0, "browser": 0, "manual": 0}
    for app in conn.execute(
        """select a.id, a.provider, a.channel, a.channel_reason, j.description, j.apply_url, cv_by_email_refused(a.company_id) as refused
           from applications a join job_postings j on j.id = a.job_id where a.dry_run = %s and a.channel_reason not like 'GATE\\_%%'
             and a.state in ('DOCUMENTS_READY','WAITING_USER_ANSWER','SUBMIT_READY','MANUAL_ONLY')""",
        (dry_run,),
    ).fetchall():
        channel, reason = classify(app)
        counts[channel.lower()] += 1
        if (channel, reason) != (app["channel"], app["channel_reason"]):
            conn.execute(
                "update applications set channel = %s, channel_reason = %s where id = %s", (channel, reason, app["id"])
            )
    conn.commit()
    return counts


def answer_lookup(conn: Conn, key: str) -> Callable[..., str | None]:
    """The candidate's approved answer for one key, by country and role. The order: what the owner wrote for this role or
    country, then the private profile file, then the general answer from the panel. Unknown stays None."""
    rows = conn.execute("select scope, value from answer_bank_scopes where key = %s", (key,)).fetchall()
    scoped = {str(r["scope"]): str(r["value"]) for r in rows}
    row = conn.execute("select value from answer_bank where key = %s", (key,)).fetchone()
    file = data("approved_answer_bank").get(key)
    general = str(file) if file is not None else (str(row["value"]) if row is not None else None)

    def lookup(country: str | None = None, role_family: str | None = None) -> str | None:
        for scope in (role_family and f"role:{role_family.upper()}", country and f"country:{country.upper()}"):
            if scope and scope in scoped:
                return scoped[scope]
        return general

    return lookup


_AUTH_NEEDS_PERMIT = re.compile(
    r"^(no|hay[ıi]r|false)\b|requires? (a )?(visa|work permit|sponsorship)|"
    r"(visa|work permit|blue card|sponsorship) (is )?(needed|required)|"
    r"need(s|ing)? (a )?(visa|work permit|sponsorship)|"
    r"willing to (relocate|obtain|apply|complete)|"
    r"(çalışma izni|vize|sponsorluk)\s*(gerekli|gerekiyor|lazım)|"
    r"not (currently )?authori[sz]ed|no (existing )?(work )?permit",
    re.I,
)
_AUTH_YES = re.compile(
    r"^(yes|evet|true)\b|\b(citizen|permanent resident|right to work|already authori[sz]ed|"
    r"legally authori[sz]ed|hold(s|ing)? (a )?(valid )?(work permit|eu blue card|residence permit))\b",
    re.I,
)


def interpret_work_authorization(answer: str | None) -> str:
    """Meaning of a candidate's work-authorization answer: AUTHORIZED, NEEDS_SPONSORSHIP, or UNKNOWN.

    Negative or permit-needed answers are matched before affirmative keywords so phrases such as
    'No, requires sponsorship' or 'EU Blue Card needed' are never misread as holding authorization.
    """
    text = (answer or "").strip()
    if not text:
        return "UNKNOWN"
    if _AUTH_NEEDS_PERMIT.search(text):
        return "NEEDS_SPONSORSHIP"
    if _AUTH_YES.search(text):
        return "AUTHORIZED"
    # Any other non-empty explicit answer from the owner is treated conservatively as needing permit verification.
    return "NEEDS_SPONSORSHIP"


def resolve_answer(conn: Conn, key: str, *, country: str | None = None, role_family: str | None = None) -> str | None:
    return answer_lookup(conn, key)(country, role_family)


def sync_answers(conn: Conn) -> dict[str, int]:
    """Tells the bridge which answers the owner has approved: names only, never the answers. A job that waited only for
    answers that exist by now goes back into the queue."""
    bank = {k: v for k, v in data("approved_answer_bank").items() if not k.startswith("_")}
    bank |= {
        r["key"]: r["value"]
        for r in conn.execute("select key, value from answer_bank").fetchall()
        if bank.get(r["key"]) is None and r["key"] in bank
    }
    scoped_keys = {r["key"] for r in conn.execute("select distinct key from answer_bank_scopes").fetchall()}
    for key, value in bank.items():
        approved = value is not None or key in scoped_keys
        conn.execute(
            """insert into answer_keys (key, state) values (%s, %s) on conflict (key) do update set state = excluded.state, updated_at = now()
               where answer_keys.state <> excluded.state""",
            (key, "APPROVED" if approved else "ASK_OWNER"),
        )
    conn.execute("delete from answer_keys where not key = any(%s)", (list(bank),))
    conn.execute(
        """update form_questions q set answered_at = now() from answer_keys k
           where q.answered_at is null and k.key = q.answer_key and k.state = 'APPROVED'"""
    )
    back = conn.execute(
        """update manual_actions m set resolved_at = now() where m.reason = 'AGENT_QUESTION' and m.resolved_at is null
             and exists (select 1 from form_questions q where q.application_id = m.application_id)
             and not exists (select 1 from form_questions q where q.application_id = m.application_id and q.answered_at is null)"""
    ).rowcount
    conn.commit()
    approved_count = sum(v is not None or k in scoped_keys for k, v in bank.items())
    return {"approved": approved_count, "missing": len(bank) - approved_count, "jobs_back": back}
