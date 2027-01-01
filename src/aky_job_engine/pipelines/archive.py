"""After a real application is confirmed, the exact files that were used go to the owner's own mailbox.

Only a copy that was found again in the Sent folder counts. Until then the files stay, however long it takes.
"""

from __future__ import annotations

import hashlib
from typing import Any

from ..adapters.gmail import File, Mail
from ..adapters.storage import Storage
from ..database import Conn, audit
from ..log import error_code, log
from ..settings import Settings
from . import packs

MIME = {"pdf": "application/pdf", "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}
ATTEMPTS = 5

WAITING = """
select k.variant_id, k.files, k.files_stored, k.application_id, k.version, k.posting_url, a.receipt_id, j.title, c.legal_name as company
from cv_packs k join applications a on a.id = k.application_id join job_postings j on j.id = k.job_id join companies c on c.id = a.company_id
where k.world = 'REAL' and k.archive_state in ('PENDING','SENDING','SENT') order by k.application_id limit %s
"""


def _key(r: dict[str, Any]) -> str:
    return f"archive:{r['application_id']}:{r['variant_id']}"


def _files(conn: Conn, store: Storage, variant_id: int) -> tuple[File, ...]:
    out = []
    for f in conn.execute(
        "select * from cv_files where variant_id = %s and deleted_at is null order by kind", (variant_id,)
    ).fetchall():
        raw = store.get(f["path"])
        if f["sha256"] and hashlib.sha256(raw).hexdigest() != f["sha256"]:
            raise RuntimeError("CV_FILE_CHANGED")
        out.append((f["path"].rsplit("/", 1)[-1], raw, MIME[f["path"].rsplit(".", 1)[-1]]))
    return tuple(out)


def _set(conn: Conn, r: dict[str, Any], state: str, code: str = "", message_id: str | None = None) -> None:
    conn.execute(
        """update cv_archives set state = %s, code = %s, message_id = coalesce(%s, message_id),
             sent_at = case when %s in ('SENT','VERIFIED') then coalesce(sent_at, now()) else sent_at end,
             verified_at = case when %s = 'VERIFIED' then now() end where application_id = %s""",
        (state, code, message_id, state, state, r["application_id"]),
    )
    if state in ("VERIFIED", "FAILED"):
        audit(conn, "applications", r["application_id"], f"ARCHIVE_{state}", {"code": code})
    conn.commit()


def run(conn: Conn, s: Settings, store: Storage, mail: Mail | None, limit: int = 5) -> dict[str, int]:
    counts = {"verified": 0, "waiting": 0, "failed": 0}
    for r in conn.execute(WAITING, (limit,)).fetchall():
        conn.commit()
        if not s.cv_archive_email or mail is None or not s.candidate_email or s.kill_switch:
            counts["waiting"] += 1
            continue
        row = conn.execute(
            """insert into cv_archives (application_id, variant_id) values (%s, %s) on conflict (application_id)
               do update set variant_id = excluded.variant_id returning *""",
            (r["application_id"], r["variant_id"]),
        ).fetchone()
        conn.commit()
        subject = f"Arşiv: {r['title']} | {r['company']}"[:200].replace("\n", " ")
        try:
            # A run that ended in the middle may have sent it already.
            found = mail.find_sent(_key(r), subject) if row and row["attempts"] else None
            if not found and row and row["attempts"] >= ATTEMPTS:
                _set(conn, r, "FAILED", row["code"] or "NOT_SEEN_IN_SENT")
                counts["failed"] += 1
                continue
            if not found:
                if r["files_stored"] < r["files"]:  # lost: the same pack is made again, or the reason is written down
                    packs.restore(conn, s, store, r["variant_id"])
                files = _files(conn, store, r["variant_id"])
                conn.execute(
                    "update cv_archives set attempts = attempts + 1, state = 'SENDING' where application_id = %s",
                    (r["application_id"],),
                )
                conn.commit()
                body = "\n".join(
                    [
                        "Bu başvuruda kullanılan CV ve ön yazı ektedir. Bu e-posta arşiv kopyasıdır, silmeyin.",
                        "",
                        f"İlan: {r['posting_url']}",
                        f"Makbuz: {r['receipt_id']}",
                        f"CV sürümü: {r['version']}",
                    ]
                )
                sent = mail.send(s.candidate_email, subject, body, _key(r), files=files)
                _set(conn, r, "SENT", "", sent)
                found = mail.find_sent(_key(r), subject)
            if found:
                _set(conn, r, "VERIFIED", "", found)
            counts["verified" if found else "waiting"] += 1
        except Exception as exc:  # one pack that cannot be archived keeps its files and stops no other
            conn.rollback()
            code = error_code(exc)
            conn.execute("update cv_archives set code = %s where application_id = %s", (code, r["application_id"]))
            conn.commit()
            counts["waiting"] += 1
            log("archive", "failed", entity_id=r["application_id"], error_code=code)
    conn.commit()
    return counts
