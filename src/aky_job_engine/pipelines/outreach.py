from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx

from ..adapters import hunter
from ..adapters.gmail import FakeMail, File, Mail, mailer
from ..adapters.storage import Storage, storage
from ..database import Conn, audit, one, scalar
from ..log import error_code, log
from ..security.crypto import decrypt, email_hash, encrypt
from ..security.policy import can_send, limit_float
from ..settings import Settings, data, limit
from ..state.idempotency import DefiniteFailure, side_effect
from ..state.transitions import transition
from . import company_site, compose, manual, packs
from .discover import key as name_key
from .requirements import extract

JOIN = """select o.*, a.state as app_state, a.dry_run as app_dry_run, a.receipt_id, a.confirmation_source, cv_by_email_refused(a.company_id) as refused, a.company_id as app_company_id, a.job_id, a.cv_variant_id, v.storage_keys,
    ct.company_id as contact_company_id, ct.verification_status, ct.email_hash, ct.confidence, ct.work_email_encrypted,
    c.legal_name as company, s.role_family, s.dimensions->>'country' as country
    from outreach o join applications a on a.id = o.application_id join contacts ct on ct.id = o.contact_id
    join companies c on c.id = a.company_id left join cv_variants v on v.id = a.cv_variant_id
    join lateral (select * from job_scores where job_id = a.job_id order by evaluated_at desc, id desc limit 1) s on true """


def _add_contact(
    conn: Conn,
    s: Settings,
    company_id: int,
    email: str,
    name: str,
    role: str,
    conf: float,
    status: str,
    source: str,
    url: str,
) -> None:
    conn.execute(
        """insert into contacts (company_id, person_name, role, work_email_encrypted, email_hash, confidence, verification_status, source, source_url, verified_at)
           values (%s,%s,%s,%s,%s,%s,%s,%s,%s,now()) on conflict (company_id, email_hash) do nothing""",
        (company_id, name, role, encrypt(email, s), email_hash(email), conf, status, source, url),
    )


def find_contacts(conn: Conn, s: Settings, app: dict[str, Any]) -> list[dict[str, Any]]:
    """The best published contact, a recruiter before a manager. A company without a published, verified address gets no mail."""
    wanted = "SYNTHETIC" if s.dry_run else "VERIFIED"
    query = """select * from contacts c where company_id = %s and verification_status = %s and confidence >= %s
               and not exists (select 1 from suppressions s where s.email_hash = c.email_hash) order by confidence desc, id"""
    args = (app["company_id"], wanted, limit_float("min_contact_confidence"))
    rows = conn.execute(query, args).fetchall()
    if not rows and s.dry_run:
        slug = name_key(app["company"]).replace(" ", "-") or "company"
        for box, name, role in (
            ("recruiting", "Synthetic Recruiter", "Talent Acquisition"),
            ("manager", "Synthetic Manager", "Commercial Manager"),
        ):
            _add_contact(
                conn, s, app["company_id"], f"{box}@{slug}.invalid", name, role, 1.0, "SYNTHETIC", "dry-run", ""
            )
    elif not rows and not re.match(r"şirket ilanda|gizli|confidential", app["company"], re.I):
        _search(conn, s, app)
    return conn.execute(query, args).fetchall()[: limit("outreach_per_company_per_30_days")]


def _due(conn: Conn, company_id: int, event: str) -> bool:
    """Each place is asked about a company once in 60 days."""
    return not scalar(
        conn,
        """select exists (select 1 from audit_log where entity_type = 'companies' and entity_id = %s
           and event_code = %s and occurred_at > now() - interval '60 days')""",
        (str(company_id), event),
    )


def _search(conn: Conn, s: Settings, app: dict[str, Any]) -> None:
    """The company's own website first, then Hunter. The general mailbox is the last resort."""
    company_id, site, desk = app["company_id"], company_site.Site(), False
    if _due(conn, company_id, "COMPANY_SITE_READ"):
        try:
            with httpx.Client(timeout=15, follow_redirects=True, headers={"User-Agent": company_site.AGENT}) as web:
                site = company_site.look(app["company"], web)
        except Exception as exc:  # one odd website must not stop the others
            log("contacts", "failed", error_code=error_code(exc))
        audit(conn, "companies", company_id, "COMPANY_SITE_READ", {"site": bool(site.domain), "desk": len(site.desk)})
        for a in site.desk[:1]:
            desk = True
            _add_contact(
                conn, s, company_id, a, "", "Application mailbox", 1.0, "VERIFIED", "company-site", site.pages[a]
            )
    people = []
    if s.hunter_key and _due(conn, company_id, "CONTACTS_SEARCHED"):
        try:
            found = hunter.search(s, app["canonical_domain"] or site.domain or None, company=app["company"])
            audit(conn, "companies", company_id, "CONTACTS_SEARCHED", {"found": len(found)})
            people = [x for x in found if x.recruiter][: 0 if desk else 1] + [x for x in found if not x.recruiter][:1]
        except hunter.HunterError as exc:
            log("contacts", "failed", error_code=error_code(exc))
    for f in people:
        _add_contact(conn, s, company_id, f.email, f.name, f.role, f.confidence, "VERIFIED", "hunter", f.source_url)
    if not desk and not people:
        for a in site.general[:1]:
            _add_contact(conn, s, company_id, a, "", "General mailbox", 1.0, "VERIFIED", "company-site", site.pages[a])


SEEN_ON = {"alert:linkedin": "LinkedIn", "alert:kariyer.net": "kariyer.net"}
_HR_ROLE_RE = re.compile(r"recruit|talent|hr|human resources|application mailbox|kariyer|ik|people", re.I)


def outreach_tier(score: int) -> str:
    """Professional outreach tier by match score: 90-100 full targeted, 80-89 HR/career desk only, <80 site only."""
    if score >= 90:
        return "TARGETED_FULL"
    if score >= 80:
        return "TARGETED_HR_ONLY"
    return "SITE_ONLY"


def write(app: dict[str, Any], contact: dict[str, Any]) -> tuple[str, str, list[str]]:
    title = compose.target_title(app["title"])
    ref = str(app.get("external_id") or "").strip()
    ref_tag = f" (Ref: {ref})" if ref and len(ref) <= 32 else ""
    applied = app.get("state") == "APPLIED_CONFIRMED" or app.get("app_state") == "APPLIED_CONFIRMED"
    named = contact["person_name"] and contact["verification_status"] == "VERIFIED"
    place = SEEN_ON.get(app["source_id"])
    me = data("writing")["mail"]
    if re.search(r"[çğıöşüÇĞİÖŞÜ]|m[uü]hendis|uzman|m[uü]d[uü]r", app["title"]):
        where = {"LinkedIn": "LinkedIn'de", "kariyer.net": "kariyer.net'te"}.get(place or "", "kariyer sayfanızda")
        intro = (
            f"{where} yayımlanan {title}{ref_tag} ilanınıza başvurumu ilettim; özgeçmişimi ve ön yazımı ekte de paylaşıyorum."
            if applied
            else f"{where} yayımlanan {title}{ref_tag} ilanınız için özgeçmişimi ve ön yazımı ekte iletiyorum."
        )
        body = (
            f"Merhaba{' ' + contact['person_name'] if named else ''},\n\n"
            f"{intro}\n\n"
            f"{me['background_tr']}\n\n"
            "Bu konuyla siz ilgilenmiyorsanız mesajımı ilgili arkadaşınıza yönlendirebilirseniz sevinirim. "
            "Yazmamı istemezseniz kısa bir yanıt yeterli, tekrar yazmam.\n\n"
            f"Saygılarımla,\n{me['signature']}"
        )
        return me["subject_tr"].format(title=title).replace("\n", " "), body, ["base-experience", "tools", "location"]
    req = extract(app["title"], app["description"] or "")
    pool = compose._ranked([f for f in compose.facts().values() if f.get("letter")], req, app["role_family"])
    first = pool[0]
    second = next(f for f in pool[1:] if f.get("employer") != first.get("employer"))
    intro_en = (
        f"I have submitted my application for the {title}{ref_tag} role at {app['company']}, published on {place or 'your careers page'}. "
        if applied
        else f"I am writing regarding the {title}{ref_tag} role at {app['company']}, published on {place or 'your careers page'}. "
    )
    body = (
        f"Dear {contact['person_name'] if named else 'Hiring Team'},\n\n"
        f"{intro_en}"
        "My CV, prepared for this role, and a cover letter are attached.\n\n"
        f"{first['letter']} {second['letter']}\n\n"
        f"{me['background_en']}\n\n"
        "If a colleague handles this role, I would be grateful if you could forward my message. "
        "If you would rather not hear from me, a short reply is enough and I will not write again.\n\n"
        f"Kind regards,\n{me['signature']}"
    )
    subject = me["subject_en"].format(title=title).replace("\n", " ")
    return subject, body, [first["fact_id"], second["fact_id"], "base-experience"]


def prepare(conn: Conn, s: Settings) -> dict[str, int]:
    counts = {"drafted": 0, "no_verified_contact": 0, "below_outreach_tier": 0}
    rows = conn.execute(
        """select a.*, j.title, j.description, j.external_id, j.url, j.source_id, c.legal_name as company, c.canonical_domain, s.role_family, s.total_score
           from applications a join job_postings j on j.id = a.job_id join companies c on c.id = a.company_id
           join lateral (select * from job_scores where job_id = j.id order by evaluated_at desc, id desc limit 1) s on true
           where a.dry_run = %s and a.state = 'APPLIED_CONFIRMED' and a.confirmation_source <> 'EMAIL_SENT' and not cv_by_email_refused(a.company_id)
             and not exists (select 1 from outreach o where o.application_id = a.id)
             and not exists (select 1 from outreach o join contacts ct on ct.id = o.contact_id where ct.company_id = a.company_id
                             and o.dry_run = a.dry_run and o.created_at > now() - interval '30 days')
           order by s.total_score desc, a.id""",
        (s.dry_run,),
    ).fetchall()
    done: set[int] = set()
    for app in rows:
        if app["company_id"] in done:
            continue
        tier = outreach_tier(int(app.get("total_score") or 0))
        if tier == "SITE_ONLY":
            counts["below_outreach_tier"] += 1
            continue
        contacts = find_contacts(conn, s, app)
        if tier == "TARGETED_HR_ONLY":
            contacts = [c for c in contacts if _HR_ROLE_RE.search(str(c.get("role") or ""))]
        if not contacts:
            counts["no_verified_contact"] += 1
            continue
        done.add(app["company_id"])
        for contact in contacts:
            subject, body, fact_ids = write(app, contact)
            why = {
                "job_id": app["job_id"],
                "application_id": app["id"],
                "contact_id": contact["id"],
                "why_this_person": contact["role"],
                "message_facts": fact_ids,
                "source_urls": [u for u in (app["url"], contact["source_url"]) if u],
            }
            conn.execute(
                """insert into outreach (application_id, contact_id, dry_run, subject, body_encrypted, template_hash, rationale)
                   values (%s,%s,%s,%s,%s,%s,%s) on conflict do nothing""",
                (
                    app["id"],
                    contact["id"],
                    s.dry_run,
                    subject,
                    encrypt(body, s),
                    hashlib.sha256(body.encode()).hexdigest(),
                    json.dumps(why),
                ),
            )
            counts["drafted"] += 1
        conn.commit()
    conn.commit()
    return counts


def add_business_days(start: date, days: int) -> date:
    while days:
        start += timedelta(days=1)
        days -= start.weekday() < 5
    return start


def plan_followups(conn: Conn, s: Settings, today: date | None = None) -> int:
    """One follow-up in the same thread, five business days later, only while nobody has answered."""
    now, n = today or datetime.now(UTC).date(), 0
    for o in conn.execute(
        (
            JOIN
            + "where o.dry_run = %s and o.outreach_kind = 'initial' and o.state = 'OUTREACH_SENT' and o.followup_count < %s"
        ).encode(),
        (s.dry_run, limit("followups_per_thread")),
    ).fetchall():
        if add_business_days(o["sent_at"].date(), limit("followup_wait_business_days")) > now:
            continue
        body = (
            "Hello,\n\nI wrote to you last week about my application below and wanted to check once whether you need anything else from me. "
            "This is my only follow-up.\n\nKind regards,\n" + data("writing")["mail"]["name"] + "\n"
        )
        conn.execute(
            """insert into outreach (application_id, contact_id, outreach_kind, dry_run, subject, body_encrypted, template_hash, thread_id, rationale)
               values (%s,%s,'followup',%s,%s,%s,%s,%s,%s) on conflict do nothing""",
            (
                o["application_id"],
                o["contact_id"],
                s.dry_run,
                f"Re: {o['subject']}",
                encrypt(body, s),
                hashlib.sha256(body.encode()).hexdigest(),
                o["thread_id"],
                json.dumps({"followup_to": o["id"]}),
            ),
        )
        conn.execute("update outreach set followup_count = followup_count + 1 where id = %s", (o["id"],))
        transition(conn, "outreach", o["id"], "FOLLOWUP_DUE")
        n += 1
    conn.commit()
    return n


def out_key(o: dict[str, Any]) -> str:
    return f"mail:{'dry' if o['dry_run'] else 'live'}:{o['application_id']}:{o['contact_id']}:{o['outreach_kind']}"


def _attachments(conn: Conn, o: dict[str, Any], s: Settings, given: Storage | None) -> tuple[File, ...]:
    if o["outreach_kind"] != "initial":
        return ()
    try:
        store = given or storage(s)
        if not (keys := o["storage_keys"]):  # deleted after its time: the same pack is made again
            packs.restore(conn, s, store, o["cv_variant_id"])
            keys = scalar(conn, "select storage_keys from cv_variants where id = %s", (o["cv_variant_id"],))
        return tuple(
            (keys[k].rsplit("/", 1)[-1], store.get(keys[k]), "application/pdf") for k in ("cv_pdf", "cover_letter_pdf")
        )
    except Exception as exc:
        raise DefiniteFailure("CV_FILE_MISSING") from exc  # the text says the CV is attached


def send(conn: Conn, s: Settings, mail: Mail | None = None, store: Storage | None = None) -> dict[str, int]:
    api = mail or mailer(s)
    if s.dry_run and not isinstance(api, FakeMail):
        raise RuntimeError("REAL_MAIL_IN_DRY_RUN")
    counts = {"sent": 0, "blocked": 0, "uncertain": 0}
    for row in conn.execute(
        "select id from outreach where dry_run = %s and state = 'OUTREACH_READY' order by id", (s.dry_run,)
    ).fetchall():
        o = one(conn, JOIN + "where o.id = %s for update of o", (row["id"],))
        # an edited letter whose PDF is not made yet: the mail waits for it
        if o["state"] != "OUTREACH_READY" or scalar(conn, "select letter_pending(%s)", (o["cv_variant_id"],)):
            conn.commit()
            continue
        conn.execute("select pg_advisory_xact_lock(hashtext('aky-send'))")  # limits are counted by one runner at a time
        verdict = can_send(conn, s, o)
        if not verdict.allowed:
            counts["blocked"] += 1
            audit(conn, "outreach", o["id"], "SEND_BLOCKED", {"reasons": list(verdict.reasons)})
            conn.commit()
            continue
        transition(conn, "outreach", o["id"], "SENDING")
        conn.commit()
        to, body = decrypt(o["work_email_encrypted"], s), decrypt(o["body_encrypted"], s)
        state, mid = side_effect(
            conn,
            "mail",
            o["id"],
            out_key(o),
            s.dry_run,
            lambda o=o, to=to, body=body: api.send(  # type: ignore[misc]
                to, o["subject"], body, out_key(o), o["thread_id"], files=_attachments(conn, o, s, store)
            ),
        )
        if state == "DONE" and mid:
            mark_sent(conn, o, mid, api)
            counts["sent"] += 1
        elif state == "RETRYABLE":
            transition(conn, "outreach", o["id"], "OUTREACH_READY")
            if scalar(conn, "select last_error_code from outbox where idempotency_key = %s", (out_key(o),)) in (
                "GMAIL_PASSWORD_REFUSED",
                "GMAIL_NOT_CONFIGURED",
            ):
                manual.add(
                    conn,
                    f"gmail-access:{date.today():%G-%V}",
                    "GMAIL_REAUTHORISE",
                    "Gmail refuses the app password. Create a new one (MANUAL_ACTIONS.md, step 4) and update GMAIL_APP_PASSWORD.",
                    s.dry_run,
                    1,
                )
                conn.commit()
                break
        elif state == "FAILED":
            transition(conn, "outreach", o["id"], "BLOCKED")
        else:
            transition(conn, "outreach", o["id"], "SEND_UNCERTAIN")
            counts["uncertain"] += 1
        conn.commit()
    return counts


def mark_sent(conn: Conn, o: dict[str, Any], message_id: str, api: Mail) -> None:
    try:
        thread = api.thread_of(message_id)
    except Exception as exc:  # the mail is out, a missing thread id must not undo that
        log("mail", "thread_unknown", entity_id=o["id"], error_code=error_code(exc))
        thread = o["thread_id"]
    transition(
        conn,
        "outreach",
        o["id"],
        "OUTREACH_SENT",
        gmail_message_id=message_id,
        thread_id=thread,
        sent_at=datetime.now(UTC),
    )
