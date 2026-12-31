"""One engine at a time, also while a second repository is being tried on the same database."""

from __future__ import annotations

import os
import time

from ..database import Conn, scalar
from ..settings import Settings


class NotActive(Exception):
    """This repository is not the active engine. The run ends without work and without an error."""


class EngineBusy(RuntimeError):
    pass


def enter(conn: Conn, s: Settings, wait_seconds: int = 600, pause: int = 10) -> None:
    """Takes the work lock for the life of this connection. Runs outside GitHub have no repository and take only the lock."""
    end = time.monotonic() + wait_seconds
    while not scalar(conn, "select engine_lock()"):
        conn.commit()
        if time.monotonic() >= end:
            raise EngineBusy("ENGINE_BUSY")
        time.sleep(pause)
    conn.commit()
    repository = os.environ.get("GITHUB_REPOSITORY", "").strip()
    if not repository:
        return
    # Asked after the lock: a switch that happened while this run waited counts.
    scheduled = bool(os.environ.get("AKY_SLOT", "").strip()) or os.environ.get("GITHUB_EVENT_NAME") == "schedule"
    verdict = scalar(conn, "select engine_enter(%s, %s, %s)", (repository, scheduled, s.dry_run))
    conn.commit()
    if verdict != "OK":
        raise NotActive
