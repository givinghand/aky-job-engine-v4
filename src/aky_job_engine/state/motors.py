"""The ten motors: each with its own switch, its own limit and its own run records. One that fails stops no other.

`requested` is what the owner wants, `effective` what the motor really does (motor_status() in the database). A switch
never opens live sending: DRY_RUN, the approved scopes and the global stop stay separate gates.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from typing import Any

from ..database import Conn, audit, one, scalar
from ..log import error_code, log
from ..settings import Settings


class Motor:
    def __init__(
        self, title: str, where: str, does: str, default: int | None = None, ceiling: int | None = None
    ) -> None:
        self.title, self.where, self.does, self.default, self.ceiling = title, where, does, default, ceiling


# `default` is the limit of one run. A motor without one takes no limit.
MOTORS: dict[str, Motor] = {
    "discovery": Motor("İlan keşfi", "discover", "Toplayıcı kaynakların belgelenmiş API'leri", 800, 1000),
    "career_pages": Motor("Şirket kariyer sayfası takibi", "discover", "Şirket panoları ve kayıtlı firmaların kariyer sayfaları", 30, 60),
    "scoring": Motor("İlan puanlama", "process", "Tam metin, eleme ve puan"),
    "cv": Motor("V18 CV üretimi", "process", "V18 üzerine ilana özel CV ve ön yazı", 15, 50),
    "api_submission": Motor("API destekli başvuru", "process", "İzinli API veya ilanın verdiği başvuru e-postası", 10, 10),
    "browser": Motor("Antigravity tarayıcı operasyonu", "Antigravity", "İzinli portallarda toplu form operasyonu", 50, 50),
    "outreach": Motor("Firma iletişimi", "outreach", "Onaylı başvurudan sonra firmaya tek e-posta"),
    "inbox": Motor("Gelen kutusu", "inbox", "İlan uyarıları, yanıtlar ve makbuzlar"),
    "cleanup": Motor("CV temizleme", "process", "CV arşivi, saklama süresi, silme ve ölçüm", 100, 500),
    "audit": Motor("Sistem denetimi", "watchdog", "Sağlık denetimi ve uyarılar"),
}  # fmt: skip


def run(conn: Conn, s: Settings, name: str, work: Callable[[int], dict[str, Any]]) -> dict[str, Any]:
    """Runs one motor and records it. Never raises: the caller goes on with the next motor and looks at `failed` at the end."""
    m = one(
        conn,
        "select m.requested, m.max_per_run, a.global_state from motors m cross join automation_state a where m.name = %s",
        (name,),
    )
    off = "SWITCHED_OFF" if m["requested"] == "OFF" else ""
    if not off and m["global_state"] != "RUNNING" and name != "audit":
        off = "GLOBAL_STOP"
    ref = os.environ.get("GITHUB_RUN_ID") or "local"
    row = one(
        conn,
        """insert into motor_runs (motor, dry_run, run_ref, outcome, code, finished_at)
           values (%s, %s, %s, %s, %s, case when %s then now() end) returning id""",
        (name, s.dry_run, ref, "SKIPPED" if off else "RUNNING", off, bool(off)),
    )["id"]
    conn.commit()
    if off:
        return {"skipped": off}
    limit = m["max_per_run"] or MOTORS[name].default or 0
    try:
        out = work(limit)
        outcome, code = ("BLOCKED", str(out["skipped"])) if out.get("skipped") else ("OK", "")
    except Exception as exc:
        conn.rollback()
        outcome, code = "FAILED", error_code(exc)
        out = {"failed": code}
        log(name, "failed", error_code=code)
    conn.execute(
        "update motor_runs set finished_at = now(), outcome = %s, code = %s, counts = %s where id = %s",
        (outcome, code, json.dumps(out), row),
    )
    conn.commit()
    return out


def raise_failed(out: dict[str, Any]) -> dict[str, Any]:
    """After every motor had its turn: a red run, so that the scheduler tries again and GitHub tells the owner."""
    if any(isinstance(v, dict) and "failed" in v for v in out.values()):
        print(json.dumps({"motors": out}))
        raise RuntimeError("MOTOR_FAILED")
    return out


def switch(conn: Conn, name: str, requested: str | None, limit: int | None, actor: str) -> None:
    """One motor. `limit` 0 goes back to the default; it may only be lowered below the ceiling, never lifted over it."""
    if name not in MOTORS:
        raise ValueError("UNKNOWN_MOTOR")
    if requested:
        conn.execute(
            "update motors set requested = %s, updated_by = %s, updated_at = now() where name = %s",
            (requested, actor, name),
        )
    if limit is not None:
        top = MOTORS[name].ceiling
        if top is None:
            raise ValueError("MOTOR_HAS_NO_LIMIT")
        if not 0 <= limit <= top:
            raise ValueError("LIMIT_TOO_HIGH")
        conn.execute(
            "update motors set max_per_run = %s, updated_by = %s, updated_at = now() where name = %s",
            (limit or None, actor, name),
        )
    audit(conn, "motors", name, "MOTOR_CHANGED", {"requested": requested, "limit": limit}, actor)
    conn.commit()


def status(conn: Conn) -> dict[str, Any]:
    rows = conn.execute("select * from motor_status()").fetchall()
    for r in rows:
        r["limit"] = r.pop("max_per_run") or MOTORS[r["motor"]].default
        r["last_run"] = r["last_run"].isoformat(timespec="seconds") if r["last_run"] else None
    return {
        "motors": rows,
        "global_state": scalar(conn, "select global_state from automation_state"),
        "bridge_mode": scalar(conn, "select bridge_mode from automation_state"),
        "applications": conn.execute("select * from application_counters order by world").fetchall(),
        "channels": conn.execute(
            """select case when dry_run then 'SIMULATED' else 'REAL' end as world, channel, channel_reason, state, count(*) as n
               from applications group by 1, 2, 3, 4 order by 1, 2, 3, 4"""
        ).fetchall(),
        "open_batches": conn.execute(
            """select b.operator_id, b.resumed, count(*) filter (where i.outcome is null) as jobs_left, count(*) as jobs
               from batches b join batch_items i on i.batch_id = b.id where b.state = 'OPEN' group by b.id"""
        ).fetchall(),
    }
