"""CV files that nobody needs any more. Counts them, and deletes them only with CV_CLEANUP_DELETE=true.

Only files under jobs/<id>/v<n>/ are ever touched. The V18 master, the profile and the backups live elsewhere. Every
record stays: which CV was made, its fingerprint and the result of the application.
"""

from __future__ import annotations

import os
import re
from typing import Any

from ..adapters.storage import Storage
from ..database import Conn, audit

FILE = re.compile(r"jobs/\d+/v\d+/[A-Za-z0-9_]+\.(pdf|docx)")

# Not while somebody applies or has to look, and not while a mail that carries the CV may still go out.
UNUSED = """
select v.id, v.storage_keys, v.job_id,
  case when not exists (select 1 from applications a where a.cv_variant_id = v.id) then 'REPLACED_BY_A_NEWER_VERSION'
       when not exists (select 1 from applications a where a.cv_variant_id = v.id and a.state <> 'CLOSED') then 'POSTING_CLOSED'
       else 'APPLIED_AND_MAILED_TO_OWNER' end as why
from cv_variants v
where v.files_deleted_at is null and v.storage_keys <> '{}' and v.created_at < now() - interval '48 hours'
  and not exists (select 1 from job_leases l where l.job_id = v.job_id and l.state in ('ACTIVE','UNCERTAIN'))
  and not exists (select 1 from applications a where a.cv_variant_id = v.id and not (
    (a.state = 'CLOSED' and a.updated_at < now() - interval '7 days')
    or (a.state = 'APPLIED_CONFIRMED' and a.updated_at < now() - interval '48 hours'
      and exists (select 1 from audit_log d where d.entity_type = 'applications' and d.entity_id = a.id::text and d.event_code = 'DIGEST_SENT')
      and (a.updated_at < now() - interval '30 days' or exists (select 1 from outreach o where o.application_id = a.id))
      and not exists (select 1 from outreach o where o.application_id = a.id and o.state in ('OUTREACH_READY','SENDING','SEND_UNCERTAIN')))))
order by v.id limit %s
"""


def run(conn: Conn, store: Storage, limit: int = 100) -> dict[str, Any]:
    delete = os.environ.get("CV_CLEANUP_DELETE", "").strip().lower() == "true"
    counts: dict[str, Any] = {"mode": "DELETE" if delete else "COUNT_ONLY", "packs": 0, "files": 0, "deleted_files": 0}
    for v in conn.execute(UNUSED, (limit,)).fetchall():
        keys = list(v["storage_keys"].values())
        if not all(FILE.fullmatch(k) for k in keys):
            raise RuntimeError("UNEXPECTED_FILE_PLACE")
        counts["packs"] += 1
        counts["files"] += len(keys)
        counts[v["why"].lower()] = counts.get(v["why"].lower(), 0) + 1
        if delete:
            for key in keys:
                store.delete(key)
            conn.execute(
                "update cv_variants set files_deleted_at = now(), storage_keys = '{}' where id = %s", (v["id"],)
            )
            audit(conn, "cv_variants", v["id"], "FILES_DELETED", {"files": len(keys), "why": v["why"]})
            conn.commit()
            counts["deleted_files"] += len(keys)
    return counts
