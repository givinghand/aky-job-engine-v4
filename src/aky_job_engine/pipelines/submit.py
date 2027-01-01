from __future__ import annotations

from datetime import UTC, datetime
from functools import partial
from typing import Any

from ..adapters.gmail import Gmail, Mail
from ..adapters.portal import AUTHORISED, Portal, SimulatedPortal, support
from ..adapters.storage import Storage, storage
from ..database import Conn, audit, one, scalar
from ..security.policy import can_submit
from ..settings import Settings, config, data
from ..state.idempotency import side_effect
from ..state.transitions import transition
from . import channels, compose, manual
from .fulltext import apply_address
from .requirements import extract

SELECT = """select a.*, j.title, j.apply_url, j.description, j.external_id, c.legal_name as company, v.storage_keys, s.total_score, s.role_family, s.flags,
    s.dimensions->>'country' as country, cv_by_email_refused(a.company_id) as refused from applications a join job_postings j on j.id = a.job_id join companies c on c.id = a.company_id
    join cv_variants v on v.id = a.cv_variant_id
    join lateral (select * from job_scores where job_id = j.id order by evaluated_at desc, id desc limit 1) s on true """


class EmailPortal:
    """Applies to the address the posting itself names: letter as text, CV and letter attached."""

    def __init__(self, app: dict[str, Any], to: str, key: str, mail: Mail, store: Storage) -> None:
        self.app, self.to, self.key, self.mail, self.store = app, to, key, mail, store

    def compose_message(self, files: dict[str, str]) -> dict[str, Any]:
        """Build the tailored email payload and verify V18 attachments without sending anything."""
        import hashlib

        app, title = self.app, compose.target_title(self.app["title"])
        family = app["role_family"] or "PROJECT_CONTROLS_PMO"
        lines = compose.letter(app["company"], title, family, extract(app["title"], app["description"] or ""))
        attached: list[tuple[str, bytes, str]] = []
        attachments_meta: list[dict[str, Any]] = []
        for kind in ("cv_pdf", "cover_letter_pdf"):
            raw = self.store.get(files[kind])
            name = files[kind].rsplit("/", 1)[-1]
            attached.append((name, raw, "application/pdf"))
            attachments_meta.append(
                {
                    "kind": kind,
                    "filename": name,
                    "size_bytes": len(raw),
                    "sha256": hashlib.sha256(raw).hexdigest(),
                }
            )
        subject = " ".join(data("writing")["mail"]["subject_en"].format(title=title).split())
        body = "\n\n".join(x.text for x in lines)
        return {
            "subject": subject,
            "body": body,
            "attached": tuple(attached),
            "attachments": attachments_meta,
            "company": app["company"],
            "title": title,
        }

    def preview(self, application_id: int, files: dict[str, str]) -> dict[str, Any]:
        """DRY_RUN preview of an official job-application email. Never sends any real email."""
        msg = self.compose_message(files)
        local_part, _, domain = self.to.partition("@")
        masked = f"{local_part[:2]}***@{domain}" if domain else "***"
        return {
            "mode": "DRY_RUN_PREVIEW",
            "application_id": application_id,
            "idempotency_key": self.key,
            "recipient_domain": domain.lower(),
            "recipient_masked": masked,
            "company": msg["company"],
            "title": msg["title"],
            "subject": msg["subject"],
            "body_length": len(msg["body"]),
            "attachments": msg["attachments"],
            "real_email_sent": False,
        }

    def submit(self, application_id: int, files: dict[str, str]) -> str:
        msg = self.compose_message(files)
        message_id = self.mail.send(self.to, msg["subject"], msg["body"], self.key, files=msg["attached"])
        if hasattr(self.mail, "find_sent"):
            verified = self.mail.find_sent(self.key, msg["subject"])
            if not verified:
                # SMTP accepted the message but Sent verification has not seen it yet: mark uncertain, never resend.
                raise RuntimeError("EMAIL_NOT_SEEN_IN_SENT")
            return verified
        return message_id


def route(app: dict[str, Any]) -> str:
    return "EMAIL" if apply_address(app["description"]) and not app["refused"] else support(app["provider"])


def missing_answers(app: dict[str, Any], owner: frozenset[str] = frozenset()) -> list[str]:
    """`owner` names the answers that the central bank or the profile has for this job's country."""
    bank = data("approved_answer_bank")
    needed = (
        ["work_authorization_outside_turkiye", "visa_sponsorship_needed"]
        if "WORK_AUTHORIZATION_QUESTION" in app["flags"]
        else []
    )
    return [k for k in needed if bank.get(k) is None and k not in owner]


def run(conn: Conn, s: Settings, portal: Portal | None = None) -> dict[str, int]:
    return hand_out(conn, s) | submit_ready(conn, s, portal)


def hand_out(conn: Conn, s: Settings) -> dict[str, int]:
    """Decides for every finished CV which way its application goes. Sends nothing, so it also runs with the API motor off."""
    counts = {"manual_only": 0, "waiting_answer": 0}
    lookups = {
        k: channels.answer_lookup(conn, k) for k in ("work_authorization_outside_turkiye", "visa_sponsorship_needed")
    }
    for app in conn.execute(
        (
            SELECT
            + "where a.dry_run = %s and a.state in ('DOCUMENTS_READY','WAITING_USER_ANSWER') order by s.total_score desc, a.id"
        ).encode(),
        (s.dry_run,),
    ).fetchall():
        if scalar(conn, "select state from applications where id = %s for update", (app["id"],)) != app["state"]:
            continue  # another runner was faster
        known = frozenset(k for k, find in lookups.items() if find(app["country"]) is not None)
        gaps = missing_answers(app, known)
        if gaps:
            # One question for all postings, not one task per posting.
            manual.add(
                conn,
                "answer:work-authorization",
                "ANSWER_NEEDED",
                "Answer once: do you hold a work permit outside Türkiye, and do you need visa sponsorship? Save it in approved_answer_bank.json of your private profile.",
                s.dry_run,
                priority=2,
            )
            if app["state"] == "DOCUMENTS_READY":
                transition(conn, "applications", app["id"], "WAITING_USER_ANSWER")
            counts["waiting_answer"] += 1
            if not s.dry_run:
                continue
            audit(conn, "applications", app["id"], "SIMULATION_SKIPPED_ANSWER_GAP", {"fields": gaps})
        cls = route(app)
        if cls in ("API_SUPPORTED", "EMAIL"):
            transition(conn, "applications", app["id"], "SUBMIT_READY")
        else:
            transition(conn, "applications", app["id"], "MANUAL_ONLY")
            why = config("policy")["portal_support"].get(app["provider"], {}).get("why", "")
            # Priority 4 keeps routine manual applications on the Dashboard without creating Todoist noise.
            manual.add(
                conn,
                f"apply:{app['id']}",
                "APPLY_BY_HAND",
                f"Open the posting, upload the prepared CV and letter ({app['storage_keys']['cv_pdf']}), submit, then record the receipt number. {why}",
                s.dry_run,
                4,
                app["job_id"],
                app["id"],
                app["apply_url"],
            )
            counts["manual_only"] += 1
    conn.commit()
    channels.run(conn, s.dry_run)
    return counts


def submit_ready(conn: Conn, s: Settings, portal: Portal | None = None, limit: int = 1000) -> dict[str, int]:
    counts = {"confirmed": 0, "blocked": 0, "uncertain": 0}
    for app in conn.execute(
        (
            SELECT + "where a.dry_run = %s and a.state = 'SUBMIT_READY' order by s.total_score desc, a.id limit %s"
        ).encode(),
        (s.dry_run, limit),
    ).fetchall():
        verdict = can_submit(conn, s, app, route(app))
        if not verdict.allowed:
            counts["blocked"] += 1
            audit(conn, "applications", app["id"], "SUBMIT_BLOCKED", {"reasons": list(verdict.reasons)})
            continue
        transition(conn, "applications", app["id"], "SUBMITTING", submitted_at=datetime.now(UTC))
        conn.commit()
        key = f"submit:{'dry' if s.dry_run else 'live'}:{app['id']}:{app['submission_intent']}"
        address = apply_address(app["description"])
        target: Portal
        if portal or s.dry_run:
            target = portal or SimulatedPortal()
        elif address:
            target = EmailPortal(app, address, key, Gmail(), storage(s))
        else:
            target = AUTHORISED[app["provider"]]
        state, receipt = side_effect(
            conn,
            "submit",
            app["id"],
            key,
            s.dry_run,
            partial(target.submit, app["id"], app["storage_keys"]),
        )
        if state == "DONE" and receipt:
            transition(conn, "applications", app["id"], "SUBMITTED_UNVERIFIED")
            transition(
                conn,
                "applications",
                app["id"],
                "APPLIED_CONFIRMED",
                receipt_id=receipt,
                confirmation_source="SIMULATED" if s.dry_run else "EMAIL_SENT" if address else "PROVIDER_API",
            )
            counts["confirmed"] += 1
        elif state == "RETRYABLE":
            transition(conn, "applications", app["id"], "SUBMIT_READY")
        elif state == "FAILED":
            transition(conn, "applications", app["id"], "SUBMISSION_FAILED")
        else:
            uncertain(conn, app, s.dry_run)
            counts["uncertain"] += 1
        conn.commit()
    conn.commit()
    return counts


def uncertain(conn: Conn, app: dict[str, Any], dry_run: bool) -> None:
    """The portal may or may not have it. Never submit again: a person looks for the receipt."""
    transition(conn, "applications", app["id"], "SUBMITTED_UNVERIFIED")
    manual.add(
        conn,
        f"receipt:{app['id']}",
        "CHECK_RECEIPT",
        "The submission ended without an answer. Check the portal or your e-mail for a receipt. Do not submit again before that.",
        dry_run,
        1,
        app["job_id"],
        app["id"],
        app.get("apply_url"),
    )


def record_receipt(conn: Conn, application_id: int, receipt_id: str, source: str, actor: str) -> None:
    """A person applied by hand and reports the receipt. Only live applications accept one."""
    if (
        source not in ("PORTAL_ID", "PORTAL_EMAIL", "USER_CONFIRMED")
        or not receipt_id.strip()
        or receipt_id.upper().startswith("SIM-")
    ):
        raise ValueError("BAD_RECEIPT")
    app = one(conn, "select * from applications where id = %s", (application_id,))
    if app["dry_run"]:
        raise ValueError("DRY_RUN_APPLICATION")
    if app["state"] != "SUBMITTED_UNVERIFIED":
        transition(conn, "applications", application_id, "SUBMITTED_UNVERIFIED", submitted_at=datetime.now(UTC))
    transition(
        conn,
        "applications",
        application_id,
        "APPLIED_CONFIRMED",
        receipt_id=receipt_id.strip(),
        confirmation_source=source,
    )
    conn.execute(
        "update manual_actions set resolved_at = now() where application_id = %s and resolved_at is null",
        (application_id,),
    )
    _close_lease(conn, app)
    audit(conn, "applications", application_id, "RECEIPT_RECORDED", {"source": source}, actor)
    conn.commit()


def _close_lease(conn: Conn, app: dict[str, Any]) -> None:
    conn.execute(
        """update job_leases set state = 'DONE', closed_at = now() where job_id = %s and dry_run = %s
           and state in ('ACTIVE','UNCERTAIN')""",
        (app["job_id"], app["dry_run"]),
    )


def not_submitted(conn: Conn, application_id: int, actor: str) -> None:
    """A person looked and found no application. Only this verdict frees the job for another try."""
    app = one(conn, "select * from applications where id = %s", (application_id,))
    if app["state"] == "SUBMITTED_UNVERIFIED":
        transition(conn, "applications", application_id, "SUBMISSION_FAILED")
        transition(conn, "applications", application_id, "MANUAL_ONLY")
    elif app["state"] != "MANUAL_ONLY":
        raise ValueError("NOT_WAITING_FOR_A_VERDICT")
    _close_lease(conn, app)
    conn.execute(
        "update manual_actions set resolved_at = now() where application_id = %s and reason = 'CHECK_RECEIPT' and resolved_at is null",
        (application_id,),
    )
    audit(conn, "applications", application_id, "NOT_SUBMITTED", actor=actor)
    conn.commit()
