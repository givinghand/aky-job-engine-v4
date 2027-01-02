"""The owner's daily intake and list.

`read` takes the research assistant's batch (schema aky.discovery.v1) out of the owner's own sent mail and hands it to
the same import the panel uses. Posting texts are data: nothing in a mail is ever executed or followed. `notify` sends
the owner, once a day, the link to the list of what is ready. Neither of them writes to anybody else.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from ..adapters.gmail import Gmail, Submission
from ..database import Conn, one, scalar
from ..log import error_code, log
from ..net import SourceError, safe_link
from ..security.policy import stopped
from ..settings import Settings
from ..state.idempotency import DefiniteFailure

TAG = "[AKY-DISCOVERY-V1]"
SCHEMA = "aky.discovery.v1"
MAX_BYTES = 5_000_000
MAX_JOBS = 500
PER_CALL = 25
PANEL = "https://givinghand.github.io/aky-job-engine-v4/#/basvuru"
ATTACHMENT = re.compile(r"AKY_DISCOVERY_\d{4}-\d{2}-\d{2}\.json", re.I)
ISTANBUL = ZoneInfo("Europe/Istanbul")


class Refused(ValueError):
    pass


def parse(raw: str) -> dict[str, Any]:
    """The batch of one JSON text. A code fence or a greeting around it is ignored."""
    if len(raw.encode()) > MAX_BYTES:
        raise Refused("TOO_LARGE")
    start, end = raw.find("{"), raw.rfind("}")
    try:
        data = json.loads(raw[start : end + 1]) if 0 <= start < end else None
    except (ValueError, RecursionError):
        data = None
    if not isinstance(data, dict):
        raise Refused("NOT_JSON")
    if data.get("schema_version") != SCHEMA:
        raise Refused("BAD_SCHEMA")
    if not isinstance(data.get("batch_id"), str) or not 0 < len(data["batch_id"].strip()) <= 100:
        raise Refused("BAD_BATCH_ID")
    jobs = data.get("jobs")
    if not isinstance(jobs, list) or not 0 < len(jobs) <= MAX_JOBS:
        raise Refused("BAD_JOB_COUNT")
    if "\\u0000" in json.dumps(jobs):  # the database cannot hold it
        raise Refused("NOT_JSON")
    return data


def _allowed(job: Any) -> bool:
    """A posting needs a public https address, on a board, an applicant system or a company's own site."""
    if not isinstance(job, dict):
        return False
    for key in ("url", "source_url"):
        try:
            safe_link(str(job.get(key) or ""))
        except (ValueError, SourceError):
            continue
        if str(job.get(key)).startswith("https://"):
            return True
    return False


def _batch_of(mail: Submission) -> dict[str, Any]:
    if mail.too_large:
        raise Refused("TOO_LARGE")
    for name, raw in mail.files:
        if ATTACHMENT.fullmatch(name.strip()):
            return parse(raw.decode("utf-8-sig", "replace"))
    return parse(mail.text)


def load(conn: Conn, data: dict[str, Any]) -> dict[str, int]:
    """One checked batch through the panel's import. Safe to repeat: a posting is matched by its link."""
    jobs = [j for j in data["jobs"] if _allowed(j)]
    counts = {"total": len(data["jobs"]), "new": 0, "duplicate": 0, "updated": 0, "needs_text": 0, "expired": 0}
    counts["invalid"] = len(data["jobs"]) - len(jobs)
    if not jobs:
        raise Refused("NO_ALLOWED_SOURCE")
    meta = {k: data.get(k) for k in ("schema_version", "batch_id", "source_agent", "scanned_at", "window_hours")}
    meta["skipped"] = counts["invalid"]
    for at in range(0, len(jobs), PER_CALL):
        args = {"items": jobs[at : at + PER_CALL], "offset": at, "run": False, "batch": meta | {"via": "gmail"}}
        out = scalar(conn, "select owner_import(%s)", (json.dumps(args),))
        for key in counts:
            if key != "total":
                counts[key] += int(out[key])
    return counts


def read(conn: Conn, mail: Gmail) -> dict[str, int]:
    counts = {"mails": 0, "refused": 0, "postings": 0, "new": 0}

    def seen(message_id: str) -> bool:
        return conn.execute("select 1 from discovery_mail where message_id = %s", (message_id,)).fetchone() is not None

    for m in mail.own(TAG, skip=seen):
        counts["mails"] += 1
        code, batch = "OK", None
        try:
            if not m.too_large and TAG not in m.subject:
                raise Refused("BAD_SUBJECT")
            data = _batch_of(m)
            batch = data["batch_id"].strip()
            out = load(conn, data)
            counts["postings"] += out["total"]
            counts["new"] += out["new"]
        except Exception as exc:
            conn.rollback()
            code = str(exc) if isinstance(exc, Refused) else error_code(exc)
            counts["refused"] += 1
            log("daily_intake", "refused", error_code=code)
        conn.execute(
            "insert into discovery_mail (message_id, code, batch_id) values (%s,%s,%s) on conflict do nothing",
            (m.message_id, code, batch),
        )
        conn.commit()
    conn.commit()
    return counts


def ready_count(conn: Conn) -> int:
    return int(
        scalar(
            conn,
            "select count(*) from assisted_jobs() where documents_ready and application_status = 'NOT_APPLIED'",
        )
    )


def summary(conn: Conn) -> dict[str, int]:
    """Counts only, for the run's public log: the list of the day as the panel shows it."""
    return dict(
        one(
            conn,
            """select count(*) filter (where application_status = 'NOT_APPLIED') as open,
               count(*) filter (where application_status = 'NOT_APPLIED' and documents_ready) as ready,
               count(*) filter (where application_status = 'NOT_APPLIED' and not documents_ready) as preparing,
               count(*) filter (where application_status = 'NOT_APPLIED' and documents_ready and drafts_ready) as with_draft
               from assisted_jobs()""",
        )
    )


def notify(conn: Conn, s: Settings, mail: Gmail, now: datetime | None = None) -> str:
    """From 11:00 Istanbul on, one mail a day to the owner's own address: how many are ready, and the link."""
    now = now or datetime.now(ISTANBUL)
    if not scalar(conn, "select notify from daily_settings"):
        return "OFF"
    if now.hour < 11:
        return "TOO_EARLY"
    forced = os.environ.get("DRY_RUN", "").strip().lower() in ("true", "1", "yes")
    if forced or stopped(conn, s):
        conn.commit()
        return "STOPPED"
    jobs = ready_count(conn)
    if not jobs:
        return "NOTHING_READY"
    day = now.date()
    taken = conn.execute(
        "insert into daily_notices (day, state, jobs) values (%s,'SENDING',%s) on conflict do nothing", (day, jobs)
    ).rowcount
    conn.commit()
    if not taken:
        return "ALREADY_SENT"
    got = one(
        conn,
        """select count(*) filter (where first_seen_at > now() - interval '24 hours') as fresh from assisted_jobs()
           where documents_ready and application_status = 'NOT_APPLIED'""",
    )
    made = one(
        conn,
        """select count(*) as cvs, count(letter_text) as letters from cv_variants
           where passed and created_at > now() - interval '24 hours'""",
    )
    kinds = conn.execute(
        """select coalesce(j.category, '') as category, count(*) as n from assisted_jobs() a join job_postings j on j.id = a.job_id
           where a.documents_ready and a.application_status = 'NOT_APPLIED' group by 1 order by 2 desc"""
    ).fetchall()
    names = {
        "CONTROLS_OFFICE": "Proje kontrol ve teknik ofis",
        "COMMERCIAL_CONTRACTS": "Ticari ve sözleşme",
        "PROJECT_ENGINEERING": "Proje ve mühendislik yönetimi",
        "CONSULTANCY_TECHNICAL": "Danışmanlık ve diğer teknik",
    }
    spread = "\n".join(f"- {names.get(k['category'], 'Diğer')}: {k['n']}" for k in kinds)
    failed = scalar(conn, "select count(*) from work_queue where work_type = 'tailor' and state = 'DEAD'")
    trouble = f"\n\nDikkat: {failed} ilanın CV'si üretilemedi, panelde 'Hazırlanıyor' altında." if failed else ""
    body = (
        f"{jobs} ilan başvuruya hazır, {got['fresh']} tanesi son 24 saatte geldi.\n"
        f"Son 24 saatte {made['cvs']} yeni CV ve {made['letters']} ön yazı hazırlandı.\n\n{spread}{trouble}\n\n{PANEL}\n\n"
        "Liste panelde. Hiçbir başvuru veya firma e-postası kendiliğinden gönderilmez."
    )
    state = "SENT"
    try:
        mail.send(mail.address, f"AKY günlük başvuru listesi hazır ({day.isoformat()})", body, f"daily-{day}")
    except DefiniteFailure as exc:  # nothing left: the next run tries again
        conn.execute("delete from daily_notices where day = %s", (day,))
        conn.commit()
        log("daily_notice", "failed", error_code=error_code(exc))
        return "FAILED"
    except Exception as exc:  # it may have left: never twice on its own
        state = "UNCERTAIN"
        log("daily_notice", "uncertain", error_code=error_code(exc))
    conn.execute("update daily_notices set state = %s, updated_at = now() where day = %s", (state, day))
    conn.commit()
    return state
