"""What has to be true before a motor may send for real. Each motor is judged alone: one that is not ready stops no other.

Codes only: they are shown on the panel and may be printed in a public log. The result is also written down, so that the
bridge and the panel can read it; no row, or an old one, counts as not ready.
"""

from __future__ import annotations

from ..adapters.gmail import configured
from ..database import Conn, scalar
from ..settings import ROOT, Settings, profile_dir
from .channels import portals

MOTORS = ("api_submission", "browser", "outreach")
# The operator can only fill the synthetic form. This changes with the code of a driver, not with a setting.
LIVE_BROWSER_DRIVER = False


def _common(conn: Conn, s: Settings, motor: str) -> list[str]:
    out = []
    if s.kill_switch or scalar(conn, "select global_state from automation_state") != "RUNNING":
        out.append("GLOBAL_STOP")
    if scalar(conn, "select requested from motors where name = %s", (motor,)) == "OFF":
        out.append("MOTOR_OFF")
    if not (s.supabase_url and s.storage_credential):
        out.append("HOSTED_STORAGE_MISSING")
    if profile_dir().resolve() == (ROOT / "examples" / "profile").resolve():
        out.append("PRIVATE_PROFILE_MISSING")
    if not s.todoist_token:  # an unclear result has to reach the owner
        out.append("OWNER_TASKS_MISSING")
    return out


def _scope(conn: Conn, s: Settings, kind: str) -> bool:
    return s.auto_scope and bool(
        scalar(
            conn,
            "select 1 from approved_scope where kind = %s and revoked_at is null and expires_at > now() limit 1",
            (kind,),
        )
    )


def blockers(conn: Conn, s: Settings, motor: str) -> list[str]:
    if motor not in MOTORS:
        raise ValueError("UNKNOWN_MOTOR")
    out = _common(conn, s, motor)
    if motor == "api_submission":
        if not s.submission_enabled:
            out.append("SUBMISSION_DISABLED")
        if not _scope(conn, s, "application"):
            out.append("NO_APPROVED_SCOPE")
        if not configured():
            out.append("MAIL_NOT_CONFIGURED")
        if not (s.candidate_email and s.candidate_phone):
            out.append("CANDIDATE_CONTACT_MISSING")
    elif motor == "outreach":
        if not s.outreach_enabled:
            out.append("OUTREACH_DISABLED")
        if not _scope(conn, s, "outreach"):
            out.append("NO_APPROVED_SCOPE")
        if not configured():
            out.append("MAIL_NOT_CONFIGURED")
        if not s.data_key:
            out.append("DATA_KEY_MISSING")
    else:
        if not LIVE_BROWSER_DRIVER:
            out.append("LIVE_DRIVER_MISSING")
        if not portals():
            out.append("NO_PERMITTED_PORTAL")
        # Only universal core answers block the browser motor globally; country/job-specific gaps block only that job.
        if scalar(
            conn,
            "select 1 from answer_keys where key in ('relocation', 'notice_period') and state = 'ASK_OWNER' limit 1",
        ):
            out.append("ANSWERS_MISSING")
        if not scalar(conn, "select 1 from answer_keys limit 1"):
            out.append("ANSWERS_NOT_READ")
    return out


def record(conn: Conn, s: Settings, motors: tuple[str, ...] = MOTORS) -> dict[str, list[str]]:
    """Writes what is missing, and whether the deletion of CV files has its own approval. Changes nothing else."""
    out = {m: blockers(conn, s, m) for m in motors}
    rows = dict(out)
    if "browser" in motors:  # only the runs that carry the deletion switch say what it is
        rows["cv_delete"] = [] if s.cv_delete else ["CV_CLEANUP_DELETE_OFF"]
    for motor, codes in rows.items():
        conn.execute(
            """insert into live_readiness (motor, ready, blockers) values (%s, %s, %s)
               on conflict (motor) do update set ready = excluded.ready, blockers = excluded.blockers, checked_at = now()""",
            (motor, not codes, codes),
        )
    conn.commit()
    return out
