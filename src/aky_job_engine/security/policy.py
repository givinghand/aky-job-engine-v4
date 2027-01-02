"""The single gate in front of every external side effect."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..database import Conn, scalar
from ..settings import Settings, config, limit


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reasons: tuple[str, ...] = ()


def stopped(conn: Conn, s: Settings) -> bool:
    return s.kill_switch or scalar(conn, "select global_state from automation_state") != "RUNNING"


def scope_covers(conn: Conn, kind: str, family: str | None, country: str | None, company: str) -> int | None:
    """Daily volume of the newest valid user-approved scope that covers this case."""
    return scalar(
        conn,
        """select max_per_day from approved_scope
           where kind = %s and revoked_at is null and expires_at > now()
             and %s = any(role_families) and %s = any(countries)
             and (companies = '{}' or %s = any(companies))
           order by approved_at desc limit 1""",
        (kind, family or "", country or "", company),
    )


def live_blockers(conn: Conn, s: Settings, motor: str) -> list[str]:
    from ..pipelines import readiness  # the pipelines use this module

    return readiness.blockers(conn, s, motor)


def can_submit(conn: Conn, s: Settings, app: dict[str, Any], support_class: str) -> Decision:
    reasons: list[str] = []
    if stopped(conn, s):
        reasons.append("KILL_SWITCH")
    if app["dry_run"] != s.dry_run:
        reasons.append("DRY_RUN_MISMATCH")
    if app["state"] != "SUBMIT_READY":
        reasons.append("NOT_SUBMIT_READY")
    blocked = scalar(
        conn,
        """select array(select b from unnest(submission_blockers(a.job_id, j.apply_url, 'primary', a.dry_run,
             (select id from submissions where application_id = a.id and state not in ('NOT_SENT','RELEASED')))) b
             where b like 'PLATFORM\\_%%' or b in ('TARGET_ALREADY_USED','CHANNEL_ALREADY_USED')
               -- a real application also needs a posting that is still open, still fits and matches its CV
               or (not a.dry_run and b in ('POSTING_CLOSED','POSTING_STALE','NOT_SHORTLISTED','CV_STALE')))
           from applications a join job_postings j on j.id = a.job_id where a.id = %s""",
        (app["id"],),
    )
    reasons.extend(blocked or [])
    if not s.dry_run:
        if live_blockers(conn, s, "api_submission"):
            reasons.append("NOT_LIVE_READY")
        if not s.submission_enabled:
            reasons.append("SUBMISSION_DISABLED")
        if support_class not in ("API_SUPPORTED", "EMAIL"):
            reasons.append("PROVIDER_NOT_API_SUPPORTED")
        cap = (
            scope_covers(conn, "application", app["role_family"], app["country"], app["company"])
            if s.auto_scope
            else None
        )
        if cap is None:
            reasons.append("NO_APPROVED_SCOPE")
        else:
            today = scalar(
                conn,
                """select count(*) from applications where not dry_run
                and submitted_at >= date_trunc('day', now() at time zone 'Europe/Istanbul') at time zone 'Europe/Istanbul'""",
            )
            if today >= min(cap, limit("applications_per_day", "applications_per_day")):
                reasons.append("DAILY_LIMIT")
        # Documents are prepared for every posting; the share per company bounds only what the engine sends itself.
        if (
            scalar(
                conn,
                """select count(*) from applications a join applications me on me.id = %s where a.company_id = me.company_id
               and a.job_id <> me.job_id and not a.dry_run and a.submitted_at > now() - interval '30 days'""",
                (app["id"],),
            )
            >= config("send_limits")["applications_per_company_per_30_days"]
        ):
            reasons.append("COMPANY_LIMIT")
    return Decision(not reasons, tuple(reasons))


def can_send(conn: Conn, s: Settings, row: dict[str, Any]) -> Decision:
    """`row` joins outreach, application, contact, company and the latest score."""
    reasons: list[str] = []
    if stopped(conn, s):
        reasons.append("KILL_SWITCH")
    if row["dry_run"] != s.dry_run or row["app_dry_run"] != s.dry_run:
        reasons.append("DRY_RUN_MISMATCH")
    if row["app_state"] != "APPLIED_CONFIRMED":
        reasons.append("APPLICATION_NOT_CONFIRMED")
    if row["confirmation_source"] == "EMAIL_SENT":
        reasons.append("APPLIED_BY_EMAIL_ALREADY")
    if row["refused"]:
        reasons.append("COMPANY_REFUSES_CV_BY_EMAIL")
    if row["contact_company_id"] != row["app_company_id"]:
        reasons.append("COMPANY_MISMATCH")
    if row["verification_status"] != ("SYNTHETIC" if s.dry_run else "VERIFIED"):
        reasons.append("CONTACT_NOT_VERIFIED")
    if scalar(conn, "select 1 from suppressions where email_hash = %s", (row["email_hash"],)):
        reasons.append("SUPPRESSED")
    sent = "('SENDING','OUTREACH_SENT','SEND_UNCERTAIN','RESPONSE_RECEIVED','FOLLOWUP_DUE','CLOSED')"
    if row["outreach_kind"] == "initial":
        recent = scalar(
            conn,
            f"""select count(*) from outreach o join contacts c on c.id = o.contact_id
                where c.company_id = %s and o.dry_run = %s and o.outreach_kind = 'initial' and o.id <> %s
                  and o.state in {sent} and coalesce(o.sent_at, o.created_at) > now() - interval '30 days'""",  # noqa: S608
            (row["app_company_id"], s.dry_run, row["id"]),
        )
        if recent >= limit("outreach_per_company_per_30_days"):
            reasons.append("COMPANY_LIMIT")
    cap: int | None = limit("outreach_per_day", "outreach_per_day")
    if not s.dry_run:
        if live_blockers(conn, s, "outreach"):
            reasons.append("NOT_LIVE_READY")
        if not s.outreach_enabled:
            reasons.append("OUTREACH_DISABLED")
        if float(row["confidence"]) < float(limit_float("min_contact_confidence")):
            reasons.append("LOW_CONFIDENCE")
        scope = (
            scope_covers(conn, "outreach", row["role_family"], row["country"], row["company"]) if s.auto_scope else None
        )
        if scope is None:
            reasons.append("NO_APPROVED_SCOPE")
        cap = min(scope or 0, cap or 0)
    today = scalar(
        conn,
        """select count(*) from outreach where dry_run = %s and (state = 'SENDING' or sent_at >=
        date_trunc('day', now() at time zone 'Europe/Istanbul') at time zone 'Europe/Istanbul')""",
        (s.dry_run,),
    )
    if today >= (cap or 0):
        reasons.append("DAILY_LIMIT")
    return Decision(not reasons, tuple(reasons))


def limit_float(name: str) -> float:
    return float(config("send_limits")[name])
