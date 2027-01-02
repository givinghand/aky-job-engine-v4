from __future__ import annotations

import hashlib
import re
import time
import unicodedata
from collections.abc import Callable
from dataclasses import replace
from typing import Any
from urllib.parse import urlsplit

from ..collectors import COLLECTORS
from ..database import Conn, audit, scalar
from ..log import error_code, log
from ..models import Batch, Posting
from ..settings import config
from .classify import FULL_TEXT
from .classify import relevant as relevant_title
from .sources import country

SITE_DETAILS = 15  # job pages opened per site and run
BUDGET_SECONDS = 420  # no new source is started after this; the workflow itself stops at 12 minutes
STALE_DAYS, ALERT_DAYS = 14, 45


def key(text: str) -> str:
    folded = unicodedata.normalize("NFKD", text.replace("ı", "i")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", folded).strip()


def digest(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()


def canonical_url(url: str) -> str:
    p = urlsplit(url)
    return f"{(p.hostname or '').lower()}{p.path.rstrip('/').lower()}"


def canonical_hash(p: Posting) -> str:
    """Same company, title, place and text, whichever board carries it."""
    return digest(key(p.company), key(p.title), key(p.location), key(p.description)[:600])


def language(text: str) -> str:
    return "tr" if len(re.findall(r"\b(ve|için|ile|olarak|deneyim|aranan)\b", text.lower())) > 5 else "en"


def same_city(a: str, b: str) -> bool:
    x, y = set(key(a).split()), set(key(b).split())
    return bool(x & y - {"turkiye", "turkey", "tr"})


def sync_registry(conn: Conn) -> None:
    reg = config("source_registry")
    # A source taken out of the registry is no longer read and no longer reported as failing.
    conn.execute(
        """update sources set permitted = false, health = 'DISABLED'
           where permitted and origin = 'CONFIG' and not (id = any(%s))""",
        ([s["id"] for s in reg["sources"]],),
    )
    for s in reg["sources"]:
        conn.execute(
            """insert into sources (id, type, base_url, terms_url, permitted, requires_key, polling_interval_minutes)
               values (%s,%s,%s,%s,%s,%s,%s) on conflict (id) do update set permitted = excluded.permitted,
               terms_url = excluded.terms_url, polling_interval_minutes = excluded.polling_interval_minutes""",
            (
                s["id"],
                s["type"],
                s.get("url", s["token"]),
                reg["terms"].get(s["type"]),
                s["permitted"],
                s.get("requires_key", False),
                s["interval_minutes"],
            ),
        )


def store(conn: Conn, p: Posting, keep_text: bool = False, origin: str = "SOURCE") -> str:
    """Insert or refresh one posting. Returns new, updated or same. `keep_text`: a person chose it, whatever its title.

    `origin` says who read the text: the SOURCE itself, the OWNER or the LOCAL_AGENT."""
    company = scalar(
        conn,
        """insert into companies (legal_name, name_key) values (%s, %s)
           on conflict (name_key) do update set last_seen = now() returning id""",
        (p.company, key(p.company)),
    )
    relevant = keep_text or relevant_title(p.title)
    # A board that lists only the title must not wipe the full text that a person or the local agent brought.
    if p.external_id and len(p.description) < FULL_TEXT:
        kept = scalar(
            conn,
            """select description from job_postings where source_id = %s and external_id = %s and jd_origin <> 'SOURCE'""",
            (p.source_id, p.external_id),
        )
        if kept:
            p = replace(p, description=kept)
            relevant, origin = True, ""
    d_hash, c_hash = digest(p.title, p.location, p.description), canonical_hash(p)
    # Postings that fail on the title keep only a hash of their text, to stay inside the free database size.
    text = p.description if relevant else None
    if p.external_id:
        old = conn.execute(
            "select id, description_hash, status from job_postings where source_id = %s and external_id = %s",
            (p.source_id, p.external_id),
        ).fetchone()
    else:
        old = conn.execute(
            "select id, description_hash, status from job_postings where source_id = %s and external_id is null and canonical_hash = %s",
            (p.source_id, c_hash),
        ).fetchone()
    if old:
        changed = old["description_hash"] != d_hash
        reopened = old["status"] == "CLOSED"
        conn.execute(
            """update job_postings set last_seen = now(), url = %s, apply_url = %s, title = %s, location = %s, description = %s,
               description_hash = %s, canonical_hash = %s, source_updated_at = %s, workplace_type = %s,
               published_at = coalesce(published_at, %s),
               requisition_id = coalesce(%s, requisition_id), jd_origin = coalesce(nullif(%s, ''), jd_origin),
               status = case when %s then 'NORMALIZED' else status end where id = %s""",
            (
                p.url,
                p.apply_url,
                p.title,
                p.location,
                text,
                d_hash,
                c_hash,
                p.source_updated_at,
                p.workplace_type,
                p.published_at,
                p.requisition_id,
                origin,
                changed or reopened,
                old["id"],
            ),
        )
        return "updated" if changed or reopened else "same"
    twin = conn.execute(
        """select id, source_id, apply_url from job_postings where company_id = %s and duplicate_of is null and status <> 'CLOSED'
           and (canonical_hash = %s or lower(split_part(apply_url, '?', 1)) = %s
                or (requisition_id = %s and source_id <> %s))
             and (requisition_id is null or %s::text is null or requisition_id = %s) order by id limit 1""",
        (
            company,
            c_hash,
            f"https://{canonical_url(p.apply_url)}",
            *(p.requisition_id, p.source_id, p.requisition_id, p.requisition_id),
        ),
    ).fetchone()
    # Same company, title and city but another text: maybe the same job on a second channel, maybe a second opening.
    near = (
        None
        if twin or not relevant
        else next(
            (
                r["id"]
                for r in conn.execute(
                    """select id, title, location from job_postings where company_id = %s and duplicate_of is null
                       and status <> 'CLOSED' and (source_id <> %s or canonical_hash = %s) order by id""",
                    (company, p.source_id, c_hash),
                )
                if key(r["title"]) == key(p.title)
                and (not r["location"] or not p.location or same_city(r["location"], p.location))
            ),
            None,
        )
    )
    # On one board, two ids with the same text are two openings only if their links differ and the board lists both:
    # applying twice to one text helps nobody, so both cases become duplicates.
    conn.execute(
        """insert into job_postings (company_id, source_id, external_id, url, apply_url, canonical_hash, title, description,
           description_hash, location, workplace_type, language, published_at, source_updated_at, duplicate_of, possible_duplicate_of,
           requisition_id, jd_origin, status)
           values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (
            company,
            p.source_id,
            p.external_id,
            p.url,
            p.apply_url,
            c_hash,
            p.title,
            text,
            d_hash,
            p.location,
            p.workplace_type,
            language(p.description),
            p.published_at,
            p.source_updated_at,
            twin["id"] if twin else None,
            near,
            p.requisition_id,
            origin or "SOURCE",
            "DUPLICATE" if twin else "NORMALIZED",
        ),
    )
    return "duplicate" if twin else "new"


def end_applications(conn: Conn, job_id: int) -> None:
    """The posting is gone or rejected. Someone may be applying right now: that result still has to find its application."""
    conn.execute(
        """update applications set state = 'CLOSED', updated_at = now() where job_id = %s and state in
           ('TAILORING','DOCUMENTS_READY','DOCUMENTS_FAILED','WAITING_USER_ANSWER','SUBMIT_READY','MANUAL_ONLY')
           and not exists (select 1 from job_leases l where l.job_id = applications.job_id and l.state in ('ACTIVE','UNCERTAIN'))""",
        (job_id,),
    )
    conn.execute("update manual_actions set resolved_at = now() where job_id = %s and resolved_at is null", (job_id,))


def close_missing(conn: Conn, source_id: str, batch: Batch) -> int:
    ids = [p.external_id for p in batch.postings if p.external_id] + batch.present
    if not batch.complete or not ids:  # an empty board looks the same as a broken one, so it closes nothing
        return 0
    rows = conn.execute(
        """update job_postings set status = 'CLOSED' where source_id = %s and status <> 'CLOSED'
           and external_id is not null and not external_id = any(%s) returning id""",
        (source_id, ids),
    ).fetchall()
    for r in rows:
        end_applications(conn, r["id"])
        audit(conn, "job_postings", r["id"], "CLOSED_AT_SOURCE")
    return len(rows)


def registered(conn: Conn) -> list[dict[str, Any]]:
    """The sources that the register of target companies led to (career_watch.py). They live in the database only."""
    rows = conn.execute(
        # What was not asked lately goes first, the most wanted companies before the others.
        """select s.id, s.type, s.base_url, s.company, s.polling_interval_minutes from sources s
           left join company_registry r on r.catalog_id = s.catalog_id where s.origin = 'REGISTER' and s.permitted
           order by coalesce(s.last_checked > now() - interval '3 hours', false), r.priority nulls last,
             s.last_checked nulls first, s.id"""
    ).fetchall()
    return [
        {
            "id": r["id"],
            "type": r["type"],
            "token": r["base_url"],
            "company": r["company"],
            "permitted": True,
            "interval_minutes": r["polling_interval_minutes"],
            "details": SITE_DETAILS,
        }
        | ({"country": country()} if r["type"] == "smartrecruiters" else {})
        for r in rows
    ]


def placeless(conn: Conn, source_id: str) -> set[str]:
    rows = conn.execute(
        """select external_id from job_postings where source_id = %s and trim(location) = '' and status <> 'CLOSED'
           and external_id is not null""",
        (source_id,),
    )
    return {r["external_id"] for r in rows}


def close_stale(conn: Conn) -> int:
    """A posting that no source has shown for two weeks, or a mail alert older than six weeks, leaves the queue."""
    rows = conn.execute(
        """update job_postings j set status = 'CLOSED' from sources s
           where s.id = j.source_id and j.status <> 'CLOSED' and s.type <> 'manual' and (
             (s.type <> 'inbox' and j.last_seen < now() - make_interval(days => %s))
             or (s.type = 'inbox' and j.first_seen_at < now() - make_interval(days => %s)))
           returning j.id""",
        (STALE_DAYS, ALERT_DAYS),
    ).fetchall()
    for r in rows:
        end_applications(conn, r["id"])
        audit(conn, "job_postings", r["id"], "CLOSED_AS_STALE")
    conn.commit()
    return len(rows)


def run(
    conn: Conn,
    only: str = "all",
    max_new: int = 300,
    force: bool = False,
    collectors: dict[str, Callable[..., Batch]] | None = None,
    boards: bool | None = None,
) -> dict[str, int]:
    """`boards`: only the boards of single companies (True), only sources that carry many companies (False), or both."""
    sync_registry(conn)
    conn.commit()
    table = collectors or COLLECTORS
    totals = {
        "fetched": 0,
        "new": 0,
        "updated": 0,
        "duplicate": 0,
        "closed": 0,
        "sources_ok": 0,
        "sources_failed": 0,
        "deferred": 0,
    }
    begun = time.monotonic()
    for src in [*config("source_registry")["sources"], *registered(conn)]:
        if time.monotonic() - begun > BUDGET_SECONDS:  # what is left stays due and goes first next time
            break
        if (
            only not in ("all", src["id"]) or not src["permitted"] or src.get("passive")
        ):  # passive: filled by mail or by hand
            continue
        if boards is not None and boards != bool(src["company"]):
            continue
        # Due by last success, not by clock: a skipped schedule is caught up by the next run.
        due = force or scalar(
            conn,
            """select last_success is null or last_success < now() - make_interval(mins => polling_interval_minutes) * 0.8
                                       from sources where id = %s""",
            (src["id"],),
        )
        if not due:
            continue
        started = time.monotonic()
        try:
            known = {
                r["external_id"]: r
                for r in conn.execute(
                    "select external_id, description_hash, url, status from job_postings where source_id = %s",
                    (src["id"],),
                )
            }
            batch = table[src["type"]](src | {"known": set(known), "reread": placeless(conn, src["id"])}, None)
            counts = {"new": 0, "updated": 0, "duplicate": 0, "same": 0}
            truncated = False
            seen = list(batch.present)
            for p in batch.postings:
                if p.external_id not in known and totals["new"] + counts["new"] >= max_new:
                    truncated = True
                    totals["deferred"] += 1
                    continue
                old = known.get(p.external_id)
                if (
                    old
                    and p.external_id
                    and old["status"] != "CLOSED"
                    and (old["url"], old["description_hash"]) == (p.url, digest(p.title, p.location, p.description))
                ):
                    seen.append(p.external_id)  # unchanged: one statement refreshes them all
                    counts["same"] += 1
                    continue
                counts[store(conn, p)] += 1
            conn.execute(
                "update job_postings set last_seen = now() where source_id = %s and external_id = any(%s)",
                (src["id"], seen),
            )
            closed = close_missing(conn, src["id"], batch)
            truncated = truncated or bool(batch.waiting)
            conn.execute(
                """update sources set last_checked = now(), listed = %s, opened = %s, unparsed = %s, waiting = %s
                   where id = %s""",
                (
                    batch.listed if batch.listed is not None else len(batch.postings),
                    batch.opened or len(batch.postings),
                    batch.unparsed or batch.skipped,
                    batch.waiting,
                    src["id"],
                ),
            )
            # A truncated source keeps its old success time, so the next run picks up the rest at once.
            # Never mark a source that listed URLs but failed to read/parse any detail page as healthy OK.
            unreadable_list = (
                bool(batch.listed)
                and not batch.postings
                and not batch.present
                and (batch.unparsed > 0 or batch.skipped > 0)
            )
            source_health = "DEGRADED" if (batch.skipped or batch.error or unreadable_list) else "OK"
            err_code = batch.error or ("LISTED_DETAILS_UNREAD" if unreadable_list else None)
            conn.execute(
                """update sources set health = %s, last_error_code = %s,
                            last_success = case when %s then last_success else now() end where id = %s""",
                (source_health, err_code, truncated, src["id"]),
            )
            conn.execute(
                """insert into sync_cursors (source_id, last_succeeded_at) values (%s, now())
                            on conflict (source_id) do update set last_succeeded_at = now()""",
                (src["id"],),
            )
            conn.commit()
        except Exception as exc:
            conn.rollback()
            code = error_code(exc)
            conn.execute(
                "update sources set health = %s, last_error_code = %s, last_checked = now() where id = %s",
                ("DISABLED" if code == "KEY_MISSING" else "FAILED", code, src["id"]),
            )
            conn.commit()
            if code != "KEY_MISSING":
                totals["sources_failed"] += 1
            log("discover", "skipped" if code == "KEY_MISSING" else "failed", source=src["id"], error_code=code)
            continue
        totals["fetched"] += len(batch.postings)
        totals["sources_ok"] += 1
        totals["closed"] += closed
        for name in ("new", "updated", "duplicate"):
            totals[name] += counts[name]
        log(
            "discover",
            source=src["id"],
            fetched=len(batch.postings),
            new=counts["new"],
            updated=counts["updated"],
            closed=closed,
            truncated=truncated,
            duration_ms=int((time.monotonic() - started) * 1000),
        )
    totals["closed"] += close_stale(conn)
    return totals
