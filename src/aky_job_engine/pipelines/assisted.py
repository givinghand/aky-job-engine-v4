"""The owner applies with the Chrome extension; the engine does everything around it.

`prepare` researches the company and drafts one mail per strong posting, before the application. Nothing leaves.
`send` mails that draft only after the owner reported a confirmed application (public.aky_assistant) and only under the
owner's own approval of this channel. It is a real side effect even while the engine's other steps simulate, so it has
its own gates: global stop, kill switch, a run forced to simulate, the approval, a published address, the limits.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import replace
from typing import Any

from ..adapters.gmail import Mail, configured, mailer
from ..adapters.storage import Storage
from ..database import Conn, audit, one, scalar
from ..log import error_code, log
from ..security.crypto import decrypt, encrypt
from ..security.policy import stopped
from ..settings import Settings, data
from ..state.idempotency import side_effect
from ..state.transitions import transition
from . import outreach

DRAFT_FROM = 75  # every suitable posting gets a draft
SEND_FROM = 80  # a mail still leaves only for the strong ones: the owner's approval was given for these
PER_RUN = 60
SENDS_PER_DAY = 5
POSITIONS_PER_COMPANY_PER_WEEK = 2
UNWANTED = re.compile(
    r"^(no-?reply|do-?not-?reply|privacy|kvkk|gdpr|dpo|support|help|accessibility|accommodations?|press|media|sales|billing|"
    r"security|abuse|webmaster|unsubscribe)\b",
    re.I,
)

POSTINGS = """select j.id as job_id, j.title, j.description, j.external_id, j.url, j.source_id, c.id as company_id,
        c.legal_name as company, c.canonical_domain, s.role_family, s.total_score
    from job_postings j join companies c on c.id = j.company_id
    join lateral (select * from job_scores where job_id = j.id order by evaluated_at desc, id desc limit 1) s on true
    left join assisted_drafts d on d.job_id = j.id
    where j.duplicate_of is null and j.status = 'SHORTLISTED' and s.total_score >= %s and length(coalesce(j.description, '')) >= 400
      and exists (select 1 from cv_variants v where v.job_id = j.id and v.passed)
      and (d.job_id is null or (d.contact_id is null and d.followup not in ('SENT','UNCERTAIN')
           and d.updated_at < now() - interval '1 day'))
    order by (j.location ~* 'istanbul') desc, s.total_score desc, j.id limit %s"""


def _best_contact(conn: Conn, s: Settings, app: dict[str, Any]) -> tuple[dict[str, Any], str] | None:
    """One published business address. A guessed or unsourced one is never chosen."""
    found = []
    for c in outreach.find_contacts(conn, s, app):
        address = decrypt(c["work_email_encrypted"], s)
        if c["verification_status"] == "VERIFIED" and c["source_url"] and not UNWANTED.match(address):
            found.append((c, address))
    found.sort(key=lambda x: not outreach._HR_ROLE_RE.search(str(x[0]["role"] or "")))
    return found[0] if found else None


def sync_profile(conn: Conn) -> None:
    """Name, address and phone for the form helper. Kept in the private database, never in a log or this repository."""
    name = str(data("writing")["mail"]["name"]).strip()
    first, _, last = name.rpartition(" ")
    values = {"full_name": name, "first_name": first, "last_name": last}
    values |= {
        "email": os.environ.get("CANDIDATE_EMAIL", "").strip(),
        "phone": os.environ.get("CANDIDATE_PHONE", "").strip(),
    }
    for key, value in values.items():
        if value:
            conn.execute(
                "insert into assisted_profile (key, value) values (%s,%s) on conflict (key) do update set value = excluded.value",
                (key, value[:200]),
            )
    conn.commit()


def prepare(conn: Conn, s: Settings, limit: int = PER_RUN) -> dict[str, int]:
    real = replace(s, dry_run=False)  # research of real companies; nothing is sent here
    counts = {"drafted": 0, "with_contact": 0, "failed": 0}
    sync_profile(conn)
    for app in conn.execute(POSTINGS, (DRAFT_FROM, limit)).fetchall():
        try:
            best = _best_contact(conn, real, app)
            contact, address = best if best else ({"person_name": None, "verification_status": "UNVERIFIED"}, "")
            subject, before, facts = outreach.write(app, contact)
            _, after, _ = outreach.write(app | {"state": "APPLIED_CONFIRMED"}, contact)
            language = "tr" if re.search(r"[çğışÇĞİŞ]|m[uü]hendis|uzman|m[uü]d[uü]r", app["title"]) else "en"
            why = {"message_facts": facts, "why_this_contact": contact.get("role") or ""}
            conn.execute(
                """insert into assisted_drafts (job_id, contact_id, recipient, language, subject, body, body_applied, rationale, followup)
                   values (%s,%s,%s,%s,%s,%s,%s,%s, case when exists (select 1 from assisted_results
                     where job_id = %s and result in ('USER_CONFIRMED','RECEIPT_CONFIRMED')) then 'QUEUED' else 'NONE' end) on conflict (job_id) do update set contact_id = excluded.contact_id,
                     recipient = excluded.recipient, subject = excluded.subject, body = excluded.body,
                     body_applied = excluded.body_applied, updated_at = now()""",
                (
                    app["job_id"],
                    contact.get("id"),
                    address,
                    language,
                    subject,
                    before,
                    after,
                    json.dumps(why),
                    app["job_id"],
                ),
            )
            conn.commit()
            counts["drafted"] += 1
            counts["with_contact"] += bool(address)
        except Exception as exc:  # one posting stops no other
            conn.rollback()
            counts["failed"] += 1
            log("assisted", "failed", entity_id=app["job_id"], error_code=error_code(exc))
    return counts


DUE = """select d.*, a.id as application_id, a.state as app_state, a.dry_run as app_dry_run, a.confirmation_source, a.cv_variant_id,
        a.company_id, v.storage_keys, ct.company_id as contact_company_id, ct.verification_status, ct.email_hash,
        cv_by_email_refused(a.company_id) as refused, s.total_score
    from assisted_drafts d
    join applications a on a.job_id = d.job_id and not a.dry_run and a.submission_intent = 'initial'
    join assisted_results r on r.job_id = d.job_id and r.result in ('USER_CONFIRMED','RECEIPT_CONFIRMED')
    join contacts ct on ct.id = d.contact_id
    left join cv_variants v on v.id = a.cv_variant_id
    join lateral (select total_score from job_scores where job_id = d.job_id order by evaluated_at desc, id desc limit 1) s on true
    where a.state = 'APPLIED_CONFIRMED' and d.followup in ('QUEUED','LIMIT','NO_VERIFIED_CONTACT')
    order by s.total_score desc, d.job_id"""


def blockers(conn: Conn, s: Settings, row: dict[str, Any]) -> list[str]:
    out = []
    if not scalar(conn, "select followup_approved()"):
        out.append("NEEDS_APPROVAL")
    if row["confirmation_source"] not in ("USER_CONFIRMED", "PORTAL_ID", "PORTAL_EMAIL"):
        out.append("NOT_ELIGIBLE")
    if row["total_score"] < SEND_FROM or row["refused"]:
        out.append("NOT_ELIGIBLE")
    if row["verification_status"] != "VERIFIED" or row["contact_company_id"] != row["company_id"]:
        out.append("NO_VERIFIED_CONTACT")
    if scalar(conn, "select 1 from suppressions where email_hash = %s", (row["email_hash"],)):
        out.append("NOT_ELIGIBLE")
    week = scalar(
        conn,
        """select count(distinct a.job_id) from outreach o join applications a on a.id = o.application_id
           where a.company_id = %s and not o.dry_run and o.state not in ('OUTREACH_READY','BLOCKED')
             and coalesce(o.sent_at, o.created_at) > now() - interval '7 days'""",
        (row["company_id"],),
    )
    today = scalar(
        conn,
        """select count(*) from outreach where not dry_run and (state = 'SENDING' or sent_at >=
           date_trunc('day', now() at time zone 'Europe/Istanbul') at time zone 'Europe/Istanbul')""",
    )
    if week >= POSITIONS_PER_COMPANY_PER_WEEK or today >= SENDS_PER_DAY:
        out.append("LIMIT")
    return out


def send(conn: Conn, s: Settings, mail: Mail | None = None, store: Storage | None = None) -> dict[str, int]:
    counts = {"sent": 0, "held": 0, "uncertain": 0}
    forced = os.environ.get("DRY_RUN", "").strip().lower() in ("true", "1", "yes")
    if forced or stopped(conn, s) or (mail is None and not configured()):
        conn.commit()
        return counts
    if scalar(conn, "select requested from motors where name = 'outreach'") == "OFF":
        conn.commit()
        return counts
    real = replace(s, dry_run=False)
    api = mail or mailer(real)
    for row in conn.execute(DUE).fetchall():
        conn.execute("select pg_advisory_xact_lock(hashtext('aky-send'))")  # limits are counted by one runner at a time
        why = blockers(conn, real, row)
        if why:
            conn.execute("update assisted_drafts set followup = %s where job_id = %s", (why[0], row["job_id"]))
            counts["held"] += 1
            conn.commit()
            continue
        body = row["body_applied"]
        conn.execute(
            """insert into outreach (application_id, contact_id, dry_run, subject, body_encrypted, template_hash, rationale)
               values (%s,%s,false,%s,%s,%s,%s) on conflict do nothing""",
            (
                row["application_id"],
                row["contact_id"],
                row["subject"],
                encrypt(body, real),
                hashlib.sha256(body.encode()).hexdigest(),
                json.dumps({"assisted": True, "job_id": row["job_id"]}),
            ),
        )
        o = one(
            conn,
            """select * from outreach where application_id = %s and contact_id = %s and outreach_kind = 'initial' for update""",
            (row["application_id"], row["contact_id"]),
        )
        if o["state"] != "OUTREACH_READY":  # sent, unclear or closed earlier: never again on its own
            conn.commit()
            continue
        transition(conn, "outreach", o["id"], "SENDING")
        conn.commit()
        key = outreach.out_key(o)
        pack = row | {"outreach_kind": "initial"}
        state, mid = side_effect(
            conn,
            "mail",
            o["id"],
            key,
            False,
            lambda pack=pack, o=o, key=key: api.send(  # type: ignore[misc]
                pack["recipient"],
                o["subject"],
                pack["body_applied"],
                key,
                files=outreach._attachments(conn, pack, real, store),
            ),
        )
        if state == "DONE" and mid:
            outreach.mark_sent(conn, o, mid, api)  # the message id and its thread come from Gmail
            followup = "SENT"
            counts["sent"] += 1
        elif state == "RETRYABLE":
            transition(conn, "outreach", o["id"], "OUTREACH_READY")
            followup = "QUEUED"
        elif state == "FAILED":
            transition(conn, "outreach", o["id"], "BLOCKED")
            followup = "BLOCKED"
        else:
            transition(conn, "outreach", o["id"], "SEND_UNCERTAIN")
            followup = "UNCERTAIN"
            counts["uncertain"] += 1
        conn.execute(
            "update assisted_drafts set followup = %s, outreach_id = %s, updated_at = now() where job_id = %s",
            (followup, o["id"], row["job_id"]),
        )
        audit(conn, "outreach", o["id"], "ASSISTED_MAIL", {"state": followup})
        conn.commit()
    conn.commit()
    return counts


def has_real_mail(conn: Conn) -> bool:
    return bool(scalar(conn, "select exists (select 1 from outreach where not dry_run and sent_at is not null)"))
