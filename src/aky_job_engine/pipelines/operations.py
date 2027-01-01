"""One source for the operating settings of the hosted engine, so that no GitHub variable has to be set.

Order of precedence: safety (global stop, kill switch, a run forced to simulate, the owner's approval of LIVE sending),
then what the owner saved on the panel, then the defaults in config/operations.yaml.
"""

from __future__ import annotations

import os
from dataclasses import replace
from typing import Any

from ..database import Conn, scalar
from ..settings import Settings, config


def enabled() -> bool:
    return os.environ.get("AKY_CENTRAL_SETTINGS", "").strip().lower() == "true"


def values(conn: Conn) -> dict[str, Any]:
    stored = conn.execute("select key, value from operating_settings").fetchall()
    return config("operations") | {r["key"]: r["value"] for r in stored}


def apply(conn: Conn, s: Settings) -> Settings:
    """The settings of this run. DRY_RUN=true in the environment still forces a simulation; nothing there can force LIVE."""
    v = values(conn)
    forced = os.environ.get("DRY_RUN", "").strip().lower() in ("true", "1", "yes")
    live = bool(scalar(conn, "select engine_live()"))
    stage = int(scalar(conn, "select pilot_stage()"))
    conn.commit()
    # Readers of these names take them from the environment.
    os.environ["SEARCH_AREAS"] = ",".join(v["search_areas"])
    os.environ["MAX_APPLICATIONS_PER_DAY"] = str(min(int(v["daily_limit"]), stage))
    for name in ("APPLY_DIGEST_ENABLED", "OWNER_EMAIL_NOTIFICATIONS_ENABLED"):
        os.environ[name] = "true" if v["gmail_notices"] is True else "false"
    assisted = v.get("assisted") is True
    os.environ["AKY_ASSISTED"] = "true" if assisted else "false"
    if assisted:  # the panel shows what really runs; a motor the owner set there keeps the owner's choice
        conn.execute(
            """update motors set requested = 'OFF', updated_by = 'assisted-mode', updated_at = now()
               where name in ('api_submission', 'browser') and updated_by <> 'owner' and requested = 'ON'"""
        )
        conn.commit()
    return replace(
        s,
        dry_run=forced or not live,
        submission_enabled=not assisted and v["application_submission"] is True,
        outreach_enabled=not assisted and v["outreach"] is True,
        auto_scope=v["auto_approved_scope"] is True,
        cv_delete=v["cv_cleanup_delete"] is True,
        cv_archive_email=v["gmail_notices"] is True,
    )


def status(conn: Conn) -> dict[str, Any]:
    """What is in force now. Names and numbers only: safe for a public run log."""
    out = scalar(conn, "select operating_status()")
    v = values(conn)
    conn.commit()
    return {
        "live": out["live"],
        "mode": v["mode"],
        "authorized": out["authorization"] is not None,
        "pilot_stage": out["stage"],
        "daily_limit": min(int(v["daily_limit"]), out["stage"]),
        "search_areas": v["search_areas"],
        "gmail_notices": v["gmail_notices"],
        "cv_cleanup_delete": v["cv_cleanup_delete"],
        "stopped": out["stopped"],
    }
