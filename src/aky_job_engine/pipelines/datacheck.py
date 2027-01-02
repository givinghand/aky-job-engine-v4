"""The audit of all stored postings and the clean-up of what is not real.

What is printed is counts and codes: run logs of a public repository are public. The rows themselves (jobs_audit.json)
go into the private bucket, and the panel reads the same rows for its owner.
"""

from __future__ import annotations

import json
from collections import Counter
from datetime import UTC, datetime
from typing import Any

from ..adapters.storage import Storage
from ..database import Conn, audit, scalar
from . import backup, classify, discover, facts

JOBS_FILE = "reports/jobs_audit.json"
PROBE = 1939  # the posting the owner reported as eliminated


def _scores(conn: Conn) -> dict[str, Any]:
    """What the current rules would decide, next to what is stored. Nothing is written."""
    from .channels import answer_lookup

    authorization = answer_lookup(conn, classify.AUTHORIZATION)
    salary = answer_lookup(conn, classify.SALARY)
    moves: Counter[str] = Counter()
    bands: Counter[str] = Counter()
    rejected: Counter[str] = Counter()
    for j in conn.execute(
        """select title, description, location, workplace_type, status from job_postings
           where duplicate_of is null and status in ('SHORTLISTED','REVIEW_REQUIRED','FILTERED_OUT','NORMALIZED')"""
    ).fetchall():
        s = classify.score(
            j["title"], j["description"] or "", j["location"], j["workplace_type"], authorization, salary
        )
        moves[f"{j['status']}>{s.status}"] += 1
        rejected.update(s.rejected or (["LOW_SCORE"] if s.status == "FILTERED_OUT" else []))
        if s.status != "FILTERED_OUT":
            bands[f"{s.total // 10 * 10}+"] += 1
    return {"transitions": dict(moves), "open_score_bands": dict(bands), "rejection_reasons": dict(rejected)}


def _count(conn: Conn, sql: str) -> dict[str, int]:
    return {str(r["k"]): int(r["n"]) for r in conn.execute(sql).fetchall()}


def _probe(conn: Conn, job_id: int) -> dict[str, Any]:
    row = conn.execute(
        """select j.status, j.duplicate_of is not null as duplicate, length(coalesce(j.description, '')) >= 400 as full_text,
             s.model_version, s.rejection_reasons, s.flags from job_postings j
           left join lateral (select * from job_scores x where x.job_id = j.id order by evaluated_at desc, id desc limit 1) s on true
           where j.id = %s""",
        (job_id,),
    ).fetchone()
    return dict(row) if row else {"found": False}


def report(conn: Conn, store: Storage) -> dict[str, Any]:
    rows = [r["x"] for r in conn.execute("select x from job_facts() as t(x)").fetchall()]
    store.put(
        JOBS_FILE,
        json.dumps(
            {"generated_at": datetime.now(UTC).isoformat(), "jobs": rows}, ensure_ascii=False, default=str
        ).encode(),
        "application/json",
    )

    def spread(key: str) -> dict[str, int]:
        return dict(Counter(str(r.get(key)) for r in rows).most_common())

    open_ = [r for r in rows if r["status"] in ("SHORTLISTED", "REVIEW_REQUIRED")]
    out: dict[str, Any] = {
        "total_records": scalar(conn, "select count(*) from job_postings"),
        "real_postings": len(rows),
        "marked_duplicate": scalar(conn, "select count(*) from job_postings where duplicate_of is not null"),
        "simulation": scalar(conn, "select purge_simulation(false)"),
        "certain_duplicates": {k: v for k, v in scalar(conn, "select merge_duplicates(false)").items() if k != "ids"},
        "possible_duplicates": scalar(
            conn,
            """select coalesce(sum(n), 0)::int from (select count(*) as n from job_postings
               where duplicate_of is null and status not in ('CLOSED','DUPLICATE') and not test_url(url)
               group by company_id, plain_title(title), plain_title(location) having count(*) > 1) x""",
        ),
        "status": spread("status"),
        "work_area": spread("work_area"),
        "open_postings": {
            k: dict(Counter(str(r.get(k)) for r in open_).most_common())
            for k in ("work_area", "seniority", "country", "validation_status")
        },
        "seniority": spread("seniority"),
        "country": spread("country"),
        "work_model": spread("work_model"),
        "platform": spread("platform"),
        "validation": spread("validation_status"),
        "publication_date": spread("published_precision"),
        "high_score_without_text": sum(
            (r["score"] or 0) >= 75 and r["validation_status"] == "TEXT_MISSING" for r in rows
        ),
        "high_score_open": sum((r["score"] or 0) >= 90 for r in open_),
        "old_rules_scores": _count(
            conn,
            """select s.model_version as k, count(*) as n from job_postings j join lateral (select model_version from job_scores
               where job_id = j.id order by evaluated_at desc, id desc limit 1) s on true
               where j.duplicate_of is null and j.status in ('SHORTLISTED','REVIEW_REQUIRED','FILTERED_OUT') group by 1""",
        ),
        "work_permit_rejections": scalar(
            conn,
            """select count(*) from job_postings j join lateral (select rejection_reasons from job_scores where job_id = j.id
               order by evaluated_at desc, id desc limit 1) s on true
               where j.status = 'FILTERED_OUT' and s.rejection_reasons && array['NO_WORK_AUTHORIZATION_PATH','NO_SPONSORSHIP']""",
        ),
        "closed_but_seen_this_week": scalar(
            conn, "select count(*) from job_postings where status = 'CLOSED' and last_seen > now() - interval '7 days'"
        ),
        "real_applications": scalar(
            conn, "select count(*) from applications where not dry_run and state = 'APPLIED_CONFIRMED'"
        ),
        "probe": _probe(conn, PROBE),
    }
    out["score_dry_run"] = _scores(conn)
    conn.commit()
    return out


def _delete_files(store: Storage, result: dict[str, Any]) -> int:
    from ..log import error_code, log

    left = 0
    for path in result.pop("paths", []):
        try:
            store.delete(path)
        except Exception as exc:  # a file that stays behind is harmless and counted
            left += 1
            log("clean", "file_kept", error_code=error_code(exc))
    return left


def clean(conn: Conn, store: Storage) -> dict[str, Any]:
    """A sealed backup first, then: facts, simulation records out, certain duplicates tied together."""
    stamp = f"{datetime.now(UTC):%Y%m%dT%H%M%SZ}"
    sealed = backup.seal(backup.dump(conn))
    store.put(f"backups/aky-before-clean-{stamp}.enc", sealed, "application/octet-stream")
    real = "select count(*) from applications where not dry_run"
    before = scalar(conn, real), scalar(conn, "select count(*) from assisted_results")
    facts.run(conn)
    removed = scalar(conn, "select purge_simulation(true)")
    merged = scalar(conn, "select merge_duplicates(true)")
    for job_id in merged.pop("ids"):
        discover.end_applications(conn, job_id)
    # test records are the only ones that may go; anything else means the rules are wrong, and nothing is kept
    lost = before[0] - scalar(conn, real)
    if lost > removed["test_postings"] or scalar(conn, "select count(*) from assisted_results") != before[1]:
        raise RuntimeError("REAL_HISTORY_WOULD_BE_LOST")
    conn.execute("update automation_state set production_clean = true")
    audit(conn, "job_postings", "all", "DATA_CLEANED", {"merged": merged["certain"]})
    conn.commit()
    removed["files_left"] = _delete_files(store, removed)
    return {"backup": f"before-clean-{stamp}", "removed": removed, "merged": merged, "after": report(conn, store)}


def keep_clean(conn: Conn, store: Storage) -> dict[str, Any]:
    if not scalar(conn, "select production_clean from automation_state"):
        conn.commit()
        return {"skipped": "NOT_CLEANED_YET"}
    removed: dict[str, Any] = scalar(conn, "select purge_simulation(true)")
    conn.commit()
    _delete_files(store, removed)
    return {k: v for k, v in removed.items() if v}
