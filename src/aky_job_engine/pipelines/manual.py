"""The exceptions queue: one row per thing only the person can do, mirrored to Todoist once."""

from __future__ import annotations

from datetime import datetime, time, timedelta
from functools import partial
from typing import Any
from zoneinfo import ZoneInfo

from ..adapters.todoist import FakeTasks, Tasks, tasks
from ..database import Conn, audit, scalar
from ..log import error_code, log
from ..settings import Settings, config
from ..state.idempotency import DefiniteFailure, side_effect

MAX_NEW_TASKS_PER_DAY = 5


def add(
    conn: Conn,
    key: str,
    reason: str,
    instructions: str,
    dry_run: bool,
    priority: int = 2,
    job_id: int | None = None,
    application_id: int | None = None,
    url: str | None = None,
) -> bool:
    full = f"dry:{key}" if dry_run else key
    row = conn.execute(
        """insert into manual_actions (action_key, reason, instructions, dry_run, priority, job_id, application_id, original_url)
           values (%s,%s,%s,%s,%s,%s,%s,%s) on conflict (action_key) do nothing returning id""",
        (full, reason, instructions, dry_run, priority, job_id, application_id, url),
    ).fetchone()
    if row:
        audit(conn, "manual_actions", row["id"], reason)
    return bool(row)


PLATFORM_REASONS = ("PLATFORM_SESSION", "PLATFORM_SECURITY")
SECURITY = "PLATFORM_SECURITY"


def due(now: datetime, urgent: bool) -> str:
    """The next time of day the owner keeps for such work (config/policy.yaml). A security problem is due at once."""
    here = now.astimezone(ZoneInfo("Europe/Istanbul"))
    if urgent:
        return here.isoformat(timespec="seconds")
    hours = sorted(config("policy")["intervention_hours"])
    for day in range(8):
        date = here.date() + timedelta(days=day)
        if date.weekday() == 6:
            continue
        for h in hours:
            slot = datetime.combine(date, time.fromisoformat(h), tzinfo=here.tzinfo)
            if slot > here:
                return slot.isoformat(timespec="seconds")
    return here.isoformat(timespec="seconds")


def _follow(conn: Conn, s: Settings, api: Tasks) -> None:
    """One task per platform problem: its text follows the facts, and it is closed once the problem is gone."""
    conn.execute("select refresh_platform_tasks()")
    conn.commit()
    rows = conn.execute(
        """select id, instructions, task_text, todoist_task_id, resolved_at from manual_actions
           where reason = any(%s) and dry_run = %s and todoist_task_id is not null and task_closed_at is null""",
        (list(PLATFORM_REASONS), s.dry_run),
    ).fetchall()
    for m in rows:
        try:
            if m["resolved_at"]:
                api.close(m["todoist_task_id"])
                conn.execute("update manual_actions set task_closed_at = now() where id = %s", (m["id"],))
            elif m["task_text"] != m["instructions"]:
                api.update(m["todoist_task_id"], f"{m['instructions']}\n\nref: todoist:{m['id']}")
                conn.execute("update manual_actions set task_text = instructions where id = %s", (m["id"],))
        except Exception as exc:  # both steps are safe to repeat on the next run
            log("todoist", "failed", entity_id=m["id"], error_code=error_code(exc))
        conn.commit()


def sync(conn: Conn, s: Settings, client: Tasks | None = None, now: datetime | None = None) -> int:
    now = now or datetime.now(ZoneInfo("Europe/Istanbul"))
    sunday = not s.dry_run and now.weekday() == 6  # no new manual work on Sundays, account security aside
    if not s.dry_run and not s.todoist_token:
        log("todoist", "skipped", error_code="KEY_MISSING")
        return 0
    try:
        api = client or tasks(s)
    except DefiniteFailure:
        log("todoist", "skipped", error_code="TODOIST_PROJECT_MISSING")
        return 0
    if not s.dry_run and isinstance(api, FakeTasks):
        raise RuntimeError("FAKE_CLIENT_IN_LIVE_MODE")
    # a resolved problem that came back before its task was closed keeps that task
    _follow(conn, s, api)
    used = scalar(
        conn,
        """select count(*) from outbox where action = 'todoist' and dry_run = %s and state = 'DONE'
                           and updated_at >= date_trunc('day', now())""",
        (s.dry_run,),
    )
    rows: list[dict[str, Any]] = conn.execute(
        """select m.*, j.title, c.legal_name from manual_actions m left join job_postings j on j.id = m.job_id
           left join companies c on c.id = j.company_id
           where m.resolved_at is null and m.todoist_task_id is null and m.dry_run = %s and m.priority <= 3
             and (m.reason = %s or not %s)
           order by (m.reason = %s) desc, m.priority, m.id limit %s""",
        (s.dry_run, SECURITY, sunday, SECURITY, max(0, MAX_NEW_TASKS_PER_DAY - used)),
    ).fetchall()
    made = 0
    for m in rows:
        about = f"{m['legal_name']} | {m['title']}" if m["title"] else m["reason"].replace("_", " ").lower()
        about = " ".join(about.split())[:200]  # posting text is data: one line, bounded
        text = "\n".join(
            x for x in (m["instructions"], m["original_url"], f"job_id: {m['job_id']}" if m["job_id"] else None) if x
        )
        key = f"todoist:{m['action_key']}"
        state, task_id = side_effect(
            conn,
            "todoist",
            m["id"],
            key,
            s.dry_run,
            partial(
                api.create,
                key,
                f"İŞ ARAMA | {about}",
                text,
                m["priority"],
                due(now, m["reason"] == SECURITY) if m["reason"] in PLATFORM_REASONS else None,
            ),
        )
        if state == "DONE" and task_id:
            conn.execute(
                "update manual_actions set todoist_task_id = %s, task_text = instructions where id = %s",
                (task_id, m["id"]),
            )
            made += 1
    conn.commit()
    return made
