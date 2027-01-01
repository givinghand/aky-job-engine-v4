from __future__ import annotations

from ..adapters.gmail import Mail
from ..adapters.todoist import Tasks
from ..database import Conn, one, scalar
from ..log import error_code, log
from ..settings import Settings
from ..state.idempotency import expire_in_flight, resolve
from ..state.transitions import transition
from .outreach import JOIN, mark_sent, out_key
from .submit import uncertain


def run(conn: Conn, s: Settings, mail: Mail | None = None, tasks: Tasks | None = None) -> dict[str, int]:
    """Settle side effects whose outcome is unknown by asking the provider. Never repeats one blindly."""
    counts = {"expired": expire_in_flight(conn), "found": 0, "retryable": 0, "left": 0}
    scalar(conn, "select expire_leases()")
    scalar(conn, "select expire_submissions()")
    conn.commit()
    for row in conn.execute(
        "select * from outbox where state = 'UNCERTAIN' and dry_run = %s order by id", (s.dry_run,)
    ).fetchall():
        try:
            if row["action"] == "submit":
                app = one(
                    conn,
                    "select a.*, j.apply_url, j.description from applications a join job_postings j on j.id = a.job_id where a.id = %s",
                    (int(row["entity_id"]),),
                )
                from .fulltext import apply_address

                found = (
                    mail.find_sent(row["idempotency_key"], "")
                    if mail and apply_address(app["description"]) and not s.dry_run
                    else None
                )
                if found:
                    resolve(conn, row["idempotency_key"], found)
                    if app["state"] == "SUBMITTING":
                        transition(conn, "applications", app["id"], "SUBMITTED_UNVERIFIED")
                    if app["state"] in ("SUBMITTING", "SUBMITTED_UNVERIFIED"):
                        transition(
                            conn,
                            "applications",
                            app["id"],
                            "APPLIED_CONFIRMED",
                            receipt_id=found,
                            confirmation_source="EMAIL_SENT",
                        )
                    conn.execute(
                        "update manual_actions set resolved_at = now() where application_id = %s and reason = 'CHECK_RECEIPT' and resolved_at is null",
                        (app["id"],),
                    )
                    counts["found"] += 1
                else:
                    if app["state"] == "SUBMITTING":
                        uncertain(conn, app, s.dry_run)
                    counts["left"] += 1
            elif row["action"] == "mail" and mail:
                o = one(conn, JOIN + "where o.id = %s", (int(row["entity_id"]),))
                if o["state"] == "SENDING":
                    transition(conn, "outreach", o["id"], "SEND_UNCERTAIN")
                found = mail.find_sent(out_key(o), o["subject"])
                resolve(conn, row["idempotency_key"], found)
                if found:
                    mark_sent(conn, o, found, mail)
                else:
                    transition(conn, "outreach", o["id"], "OUTREACH_READY")
                counts["found" if found else "retryable"] += 1
            elif row["action"] == "todoist" and tasks:
                found = tasks.find(row["idempotency_key"])
                resolve(conn, row["idempotency_key"], found)
                if found:
                    conn.execute(
                        "update manual_actions set todoist_task_id = %s where id = %s", (found, int(row["entity_id"]))
                    )
                counts["found" if found else "retryable"] += 1
            else:
                counts["left"] += 1
            conn.commit()
        except Exception as exc:
            conn.rollback()
            counts["left"] += 1
            log("reconcile", "failed", entity_id=row["id"], error_code=error_code(exc))
    # The provider answered, but the runner died before the state was written.
    for app in conn.execute(
        """select a.id, x.provider_message_id as receipt from applications a join outbox x on x.action = 'submit' and x.entity_id = a.id::text
            where a.state = 'SUBMITTING' and a.dry_run = %s and x.state = 'DONE'""",
        (s.dry_run,),
    ).fetchall():
        transition(conn, "applications", app["id"], "SUBMITTED_UNVERIFIED")
        transition(
            conn,
            "applications",
            app["id"],
            "APPLIED_CONFIRMED",
            receipt_id=app["receipt"],
            confirmation_source="SIMULATED"
            if s.dry_run
            else "EMAIL_SENT"
            if app["receipt"].startswith("<")
            else "PROVIDER_API",
        )
        counts["found"] += 1
    if mail:
        for o in conn.execute(
            (
                JOIN
                + """join outbox x on x.action = 'mail' and x.entity_id = o.id::text
                where o.state = 'SENDING' and o.dry_run = %s and x.state = 'DONE'"""
            ).encode(),
            (s.dry_run,),
        ).fetchall():
            sent = one(conn, "select provider_message_id from outbox where idempotency_key = %s", (out_key(o),))
            mark_sent(conn, o, sent["provider_message_id"], mail)
            counts["found"] += 1
    for app in conn.execute(
        """select id from applications a where state = 'SUBMITTING' and dry_run = %s and updated_at < now() - interval '15 minutes'
            and not exists (select 1 from outbox x where x.action = 'submit' and x.entity_id = a.id::text)""",
        (s.dry_run,),
    ).fetchall():
        transition(conn, "applications", app["id"], "SUBMIT_READY")
        counts["retryable"] += 1
    # A crash between the claim and the outbox row: the provider was never called.
    for o in conn.execute(
        (
            JOIN  # noqa: S608 - constant text
            + """where o.state = 'SENDING' and o.dry_run = %s and o.created_at < now() - interval '15 minutes'
            and not exists (select 1 from outbox x where x.action = 'mail' and x.entity_id = o.id::text)"""
        ).encode(),
        (s.dry_run,),
    ).fetchall():
        transition(conn, "outreach", o["id"], "OUTREACH_READY")
        counts["retryable"] += 1
    conn.commit()
    return counts
