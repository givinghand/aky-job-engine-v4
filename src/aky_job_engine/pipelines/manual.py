"""The exceptions queue: one row per thing only the person can do, mirrored to Todoist once."""

from __future__ import annotations

from datetime import datetime
from functools import partial
from typing import Any
from zoneinfo import ZoneInfo

from ..adapters.todoist import FakeTasks, Tasks, tasks
from ..database import Conn, audit, scalar
from ..log import log
from ..settings import Settings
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


def sync(conn: Conn, s: Settings, client: Tasks | None = None, now: datetime | None = None) -> int:
    if not s.dry_run and (now or datetime.now(ZoneInfo("Europe/Istanbul"))).weekday() == 6:
        return 0  # no new manual work on Sundays; the rows wait for Monday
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
           order by m.priority, m.id limit %s""",
        (s.dry_run, max(0, MAX_NEW_TASKS_PER_DAY - used)),
    ).fetchall()
    made = 0
    for m in rows:
        about = f"{m['legal_name']} | {m['title']}" if m["title"] else m["reason"].replace("_", " ").lower()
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
            partial(api.create, key, f"İŞ ARAMA | {about}", text, m["priority"]),
        )
        if state == "DONE" and task_id:
            conn.execute("update manual_actions set todoist_task_id = %s where id = %s", (task_id, m["id"]))
            made += 1
    conn.commit()
    return made
