"""A posting the owner found on any site: pasted once, then scored, tailored and queued like the others."""

from __future__ import annotations

from ..collectors.inbox_alerts import job_ref
from ..database import Conn, one
from ..log import error_code
from ..models import Posting
from ..net import safe_link, to_text
from . import classify, discover
from .classify import FULL_TEXT


def place(link: str) -> tuple[str, str, str]:
    """Source, id and address of a link, the same for the owner, the local agent and an alert e-mail."""
    ref = job_ref(link)
    if ref:
        return ref[0], ref[1], ref[2]
    return "manual:owner", discover.digest(discover.canonical_url(link))[:20], link


def add(conn: Conn, title: str, company: str, url: str, location: str, text: str, actor: str) -> int:
    title, company, text = to_text(title), to_text(company), to_text(text)
    if not title or not company:
        raise ValueError("TITLE_AND_COMPANY_NEEDED")
    if len(text) < FULL_TEXT:  # without its text a posting has no criteria to tailor to
        raise ValueError("POSTING_TEXT_TOO_SHORT")
    link = safe_link(url)
    source, ext, link = place(link)
    discover.sync_registry(conn)
    discover.store(
        conn, Posting(source, ext, company, title, link, link, location.strip(), text), keep_text=True, origin="OWNER"
    )
    row = one(
        conn, "select id, duplicate_of from job_postings where source_id = %s and external_id = %s", (source, ext)
    )
    job = int(row["duplicate_of"] or row["id"])
    classify.run(conn)
    classify.override(conn, job, "SHORTLISTED", actor, "Added by the owner")
    conn.commit()
    return job


def drain(conn: Conn) -> dict[str, int]:
    """Postings from the local agent. Scored like every other posting: nobody shortlists them in advance."""
    counts = {"new": 0, "updated": 0, "same": 0, "duplicate": 0, "refused": 0}
    rows = conn.execute("select * from intake_inbox where processed_at is null order by id limit 200").fetchall()
    if rows:
        discover.sync_registry(conn)
        conn.commit()
    for r in rows:
        job = code = None
        try:
            source, ext, link = place(safe_link(r["url"]))
            text = to_text(r["full_text"])
            # Requirements handed in apart from the description still belong to the posting the CV is tailored to.
            extra = to_text(str(r["details"].get("requirements") or ""))
            if len(text) >= FULL_TEXT and extra and extra not in text:
                text = f"{text}\nRequirements:\n{extra}"
            p = Posting(
                source, ext, to_text(r["employer"]), to_text(r["title"]), link, link, to_text(r["location"]), text
            )
            p.requisition_id = r["requisition_id"]
            known = conn.execute(
                "select id, duplicate_of, length(coalesce(description, '')) as size from job_postings where source_id = %s and external_id = %s",
                (source, ext),
            ).fetchone()
            # A title from a list page never replaces a full text that is already there.
            if known and len(text) < FULL_TEXT:
                job = known["duplicate_of"] or known["id"]
                counts["same"] += 1
            else:
                counts[discover.store(conn, p, origin="LOCAL_AGENT" if len(text) >= FULL_TEXT else "SOURCE")] += 1
                row = one(
                    conn,
                    "select id, duplicate_of from job_postings where source_id = %s and external_id = %s",
                    (source, ext),
                )
                job = row["duplicate_of"] or row["id"]
        except Exception as exc:
            conn.rollback()
            code = error_code(exc)
            counts["refused"] += 1
        conn.execute(
            "update intake_inbox set processed_at = now(), job_id = %s, error_code = %s where id = %s",
            (job, code, r["id"]),
        )
        conn.commit()
    return counts
