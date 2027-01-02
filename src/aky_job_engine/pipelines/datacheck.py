"""The audit of all stored postings and the clean-up of what is not real.

What is printed is counts and codes: run logs of a public repository are public. The rows themselves (jobs_audit.json)
go into the private bucket, and the panel reads the same rows for its owner.
"""

from __future__ import annotations

import base64
import gzip
import json
import re
import time
from collections import Counter
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

import httpx
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from ..adapters.storage import Storage
from ..database import Conn, audit, scalar
from . import backup, classify, discover, facts

JOBS_FILE = "reports/jobs_audit.json"
DUPLICATES_FILE = "reports/possible_duplicates.json"
NEVER_ASKED = re.compile(r"(^|\.)(linkedin|kariyer|indeed|glassdoor)\.|(^|\.)(localhost|internal|local)$|^[0-9.]+$")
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


def consistency(conn: Conn) -> dict[str, int]:
    """Where the stored fields of an open posting disagree with what its own title or place line says. Counts only:
    it finds contradictions and gaps, it is not a reading of the text by a person."""
    rows = conn.execute(
        """select title, location, level, country_code, work_area, work_model, description from job_postings
           where duplicate_of is null and status in ('SHORTLISTED','REVIEW_REQUIRED')"""
    ).fetchall()
    out: Counter[str] = Counter(checked=len(rows))
    for r in rows:
        title, where, text = facts.plain(r["title"]), r["location"] or "", facts.plain(r["description"] or "")
        out["manager_title_other_rank"] += bool(re.search(r"manag|mudur", title)) and r["level"] not in (
            "MANAGER", "SENIOR_MANAGER", "DIRECTOR", "EXECUTIVE", "LEAD_CHIEF")  # fmt: skip
        out["place_named_no_country"] += bool(where.strip()) and r["country_code"] is None
        out["several_places"] += len({code for code, p in facts.PLACES.items() if re.search(p, facts.plain(where))}) > 1
        out["hybrid_in_text_not_in_field"] += r["work_model"] != "HYBRID" and bool(
            re.search(r"hybrid (work|role|position|model)|hibrit calisma", text)
        )
        out["area_other"] += r["work_area"] == "OTHER"
    return dict(out)


def check_links(conn: Conn, client: httpx.Client | None = None, pause: float = 1.0) -> dict[str, Any]:
    """Opens the link of every open suitable posting once. 404 and 410 mean gone; a refusal, a wall or an error means
    unknown, never gone. Platforms that do not want automated visits are not asked at all."""
    rows = conn.execute(
        """select id, url, coalesce(last_seen > now() - interval '48 hours', false) and source_id not in ('manual:owner') as listed
           from job_postings where duplicate_of is null and status in ('SHORTLISTED','REVIEW_REQUIRED') order by id"""
    ).fetchall()
    conn.commit()
    web = client or httpx.Client(
        timeout=20, follow_redirects=True, max_redirects=5, headers={"User-Agent": "job-engine/0.1"}
    )
    last: dict[str, float] = {}
    counts: Counter[str] = Counter()
    for r in rows:
        host = (urlsplit(r["url"]).hostname or "").lower()
        state, why = "UNKNOWN", "NOT_ASKED"
        if r["url"].startswith("https://") and "." in host and not NEVER_ASKED.search(host):
            time.sleep(max(0.0, pause - (time.monotonic() - last.get(host, 0.0))))
            try:
                with web.stream("GET", r["url"]) as got:
                    why = f"HTTP_{got.status_code}"
                    state = "GONE" if got.status_code in (404, 410) else "OK" if got.status_code == 200 else "UNKNOWN"
            except httpx.HTTPError:
                why = "NETWORK"
            last[host] = time.monotonic()
        counts[f"{state}:{why}"] += 1
        conn.execute(
            "update job_postings set link_status = %s, link_checked_at = now() where id = %s", (state, r["id"])
        )
        # gone, and the source does not list it any more: closed. A source that still lists it wins over one 404.
        if state == "GONE" and not r["listed"]:
            conn.execute("update job_postings set status = 'CLOSED' where id = %s", (r["id"],))
            discover.end_applications(conn, r["id"])
            audit(conn, "job_postings", r["id"], "CLOSED_LINK_GONE")
            counts["closed"] += 1
        conn.commit()
    return {"checked": len(rows), "results": dict(counts)}


def sealed_sample(conn: Conn, public_key: str, size: int = 30) -> str:
    """A sample of open suitable postings with their stored fields, readable only with the private half of the given key.

    The owner allowed this on 2 January 2027 for the check of the classification: the run log is public, so what is
    printed is encrypted. Only the posting itself and its fields go in, nothing about the owner."""
    rows = conn.execute(
        """select j.id as job_id, j.title, c.legal_name as company, j.location, j.workplace_type, j.work_area, j.work_area_tags,
             j.industry, j.level, j.country_code, j.city, j.work_model, j.employment_type, j.status, j.description
           from job_postings j join companies c on c.id = j.company_id
           where j.duplicate_of is null and j.status in ('SHORTLISTED','REVIEW_REQUIRED') and length(coalesce(j.description, '')) >= 400
           order by md5(j.id::text) limit %s""",
        (size,),
    ).fetchall()
    conn.commit()
    key = serialization.load_der_public_key(base64.b64decode(public_key, validate=True))
    if not isinstance(key, rsa.RSAPublicKey) or key.key_size < 3072:
        raise ValueError("SAMPLE_KEY_TOO_WEAK")
    secret = Fernet.generate_key()
    oaep = padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None)
    body = Fernet(secret).encrypt(gzip.compress(json.dumps(rows, ensure_ascii=False, default=str).encode()))
    return base64.b64encode(key.encrypt(secret, oaep)).decode() + "." + body.decode()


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

    review = conn.execute("select * from possible_duplicates()").fetchall()
    store.put(DUPLICATES_FILE, json.dumps(review, ensure_ascii=False).encode(), "application/json")

    def spread(key: str) -> dict[str, int]:
        return dict(Counter(str(r.get(key)) for r in rows).most_common())

    open_ = [r for r in rows if r["status"] in ("SHORTLISTED", "REVIEW_REQUIRED")]
    out: dict[str, Any] = {
        "total_records": scalar(conn, "select count(*) from job_postings"),
        "real_postings": len(rows),
        "marked_duplicate": scalar(conn, "select count(*) from job_postings where duplicate_of is not null"),
        "simulation": scalar(conn, "select purge_simulation(false)"),
        "certain_duplicates": {k: v for k, v in scalar(conn, "select merge_duplicates(false)").items() if k != "ids"},
        "possible_duplicates": {"groups": len({r["job_id"] for r in review}), "extra_postings": len(review)},
        "links_open": dict(Counter(str(r["link_status"]) for r in open_).most_common()),
        "consistency_open": consistency(conn),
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
