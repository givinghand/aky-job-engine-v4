"""Synthetic postings through the whole DRY_RUN pipeline. No network call is made."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any
from unittest import mock

import httpx

from aky_job_engine.collectors import ashby, greenhouse, lever
from aky_job_engine.database import Conn
from aky_job_engine.pipelines import classify, discover, manual, outreach, reconcile, submit, tailor
from aky_job_engine.settings import ROOT, Settings, config
from aky_job_engine.state.transitions import transition

SOURCES = [
    {"id": f"{t}:demo", "type": t, "token": "demo", "company": c, "permitted": True, "interval_minutes": 60}  # nosec B105
    for t, c in (("greenhouse", "Demo Data Centres"), ("lever", "Demo EPC"), ("ashby", "Demo Consulting"))
]


def client() -> httpx.Client:
    def answer(request: httpx.Request) -> httpx.Response:
        name = {
            "boards-api.greenhouse.io": "greenhouse",
            "api.lever.co": "lever",
            "api.ashbyhq.com": "ashby",
        }[request.url.host]
        return httpx.Response(200, content=(ROOT / f"data/fixtures/{name}.json").read_bytes())

    return httpx.Client(transport=httpx.MockTransport(answer))


def collect(conn: Conn, force: bool = True) -> dict[str, int]:
    web = client()
    table = {
        n: (lambda src, _c, run=m.run: run(src, web))
        for n, m in (("greenhouse", greenhouse), ("lever", lever), ("ashby", ashby))
    }
    registry = {**config("source_registry"), "sources": SOURCES}
    with mock.patch.object(discover, "config", lambda name: registry if name == "source_registry" else config(name)):
        return discover.run(conn, force=force, collectors=table)


def owner_applies(conn: Conn) -> int:
    """Stands in for the owner or the local agent in simulation: every waiting application gets a SIM receipt."""
    rows = conn.execute(
        "select id from applications where dry_run and state = 'MANUAL_ONLY' order by id for update skip locked"
    ).fetchall()
    for r in rows:
        transition(conn, "applications", r["id"], "SUBMITTED_UNVERIFIED", submitted_at=datetime.now(UTC))
        transition(conn, "applications", r["id"], "APPLIED_CONFIRMED", receipt_id=f"SIM-{r['id']}", confirmation_source="SIMULATED")  # fmt: skip
    conn.commit()
    return len(rows)


def pipeline(conn: Conn, s: Settings) -> dict[str, Any]:
    if not s.dry_run:
        raise RuntimeError("DEMO_NEEDS_DRY_RUN")
    out: dict[str, Any] = {"discover": collect(conn), "score": classify.run(conn), "tailor": tailor.run(conn, s)}
    out["submit"] = submit.run(conn, s)
    out["applied"] = owner_applies(conn)
    out["prepare"] = outreach.prepare(conn, s)
    out["send"] = outreach.send(conn, s)
    out["todoist"] = manual.sync(conn, s)
    out["reconcile"] = reconcile.run(conn, s)
    return out


if __name__ == "__main__":
    from aky_job_engine.database import connect, migrate

    settings = Settings()
    migrate(settings)
    with connect(settings) as c:
        print(json.dumps(pipeline(c, settings), indent=1))
