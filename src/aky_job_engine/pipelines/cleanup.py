"""The end of a CV pack: archive copy, waiting time, deletion, and what the bucket holds.

Who may go is decided in one place, the view `cv_packs`. Files are deleted only with CV_CLEANUP_DELETE on, which is its own
approval, and never in DRY_RUN; otherwise the motor names what it would delete and deletes nothing.
Only generated files under jobs/<job>/v<version>/ can ever be touched. The V18 master, the profile and the backups live
elsewhere, and every record stays.
"""

from __future__ import annotations

import re
import uuid
from typing import Any

from ..adapters.gmail import Mail
from ..adapters.storage import Storage
from ..database import Conn, audit, one, scalar
from ..log import error_code, log
from ..settings import Settings, config
from . import archive

AREAS = ("jobs", "profile", "backups")


def sync_policy(conn: Conn) -> dict[str, int]:
    keep = {k: int(v.get("hours", 0)) + 24 * int(v.get("days", 0)) for k, v in config("cv_retention")["keep"].items()}
    for policy, hours in keep.items():  # the database refuses less than 48 hours for APPLIED and 24 for the others
        n = conn.execute(
            """update cv_retention set keep_hours = %s, updated_at = case when keep_hours = %s then updated_at else now() end where policy = %s""",
            (hours, hours, policy),
        ).rowcount
        if n != 1:
            raise RuntimeError("UNKNOWN_RETENTION_POLICY")
    conn.commit()
    return keep


def _own(path: str, job_id: int, version: int) -> bool:
    return bool(re.fullmatch(rf"jobs/{job_id}/v{version}/[A-Za-z0-9_]+\.(pdf|docx)", path))


def _delete(conn: Conn, store: Storage, variant_id: int) -> tuple[int, int]:
    """Files and bytes. Asks again under a lock: a claim of the same job has to wait until this is done."""
    job = scalar(conn, "select job_id from cv_variants where id = %s", (variant_id,))
    if not conn.execute("select 1 from job_postings where id = %s for update skip locked", (job,)).fetchone():
        return 0, 0  # somebody works on this job right now
    conn.execute("select 1 from applications where job_id = %s for update", (job,))
    v = one(conn, "select * from cv_packs where variant_id = %s", (variant_id,))
    if v["delete_state"] != "DUE":
        return 0, 0
    if scalar(
        conn,
        """select 1 from submissions where cv_variant_id = %s and dry_run = %s
           and state in ('RESERVED','SUBMITTING','RECONCILIATION_REQUIRED') limit 1""",
        (variant_id, v["world"] == "SIMULATED"),
    ):
        return 0, 0  # another channel is in the middle of using it, or nobody knows yet
    files = conn.execute(
        "select * from cv_files where variant_id = %s and deleted_at is null for update", (variant_id,)
    ).fetchall()
    if not all(_own(f["path"], v["job_id"], v["version"]) for f in files):
        raise RuntimeError("UNEXPECTED_FILE_PLACE")
    for f in files:
        store.delete(f["path"])  # a file that is gone already is no error
    left = store.sizes(f"jobs/{v['job_id']}/v{v['version']}")
    if any(f["path"] in left for f in files):
        raise RuntimeError("FILE_STILL_THERE")
    conn.execute("update cv_files set deleted_at = now() where variant_id = %s and deleted_at is null", (variant_id,))
    conn.execute("update cv_variants set files_deleted_at = now(), storage_keys = '{}' where id = %s", (variant_id,))
    audit(conn, "cv_variants", variant_id, "FILES_DELETED", {"files": len(files), "policy": v["policy"]})
    return len(files), sum(f["bytes"] or 0 for f in files)


def measure(conn: Conn, store: Storage) -> dict[str, Any]:
    """What really lies in the bucket, compared with the records."""
    seen = store.sizes("")
    areas = {a: {"files": 0, "bytes": 0} for a in (*AREAS, "other")}
    for path, size in seen.items():
        area = path.split("/", 1)[0]
        a = areas[area if area in AREAS else "other"]
        a["files"] += 1
        a["bytes"] += size
    for name, a in areas.items():
        conn.execute("insert into storage_samples (area, files, bytes) values (%s, %s, %s)", (name, a["files"], a["bytes"]))  # fmt: skip
    known = {
        r["path"]: r for r in conn.execute("select variant_id, kind, path, bytes, deleted_at from cv_files").fetchall()
    }
    for path, r in known.items():
        if path in seen and r["bytes"] != seen[path]:
            conn.execute("update cv_files set bytes = %s where variant_id = %s and kind = %s", (seen[path], r["variant_id"], r["kind"]))  # fmt: skip
    conn.execute(
        """update cv_files set missing_since = case when path = any(%s) then null else coalesce(missing_since, now()) end
           where deleted_at is null""",
        (list(seen),),
    )
    conn.commit()
    total = sum(a["bytes"] for a in areas.values())
    return {
        "areas": areas,
        "bytes": total,
        "percent_of_limit": round(100 * total / int(config("cv_retention")["storage_limit_bytes"]), 2),
        # Both are reported and never repaired by the motor.
        "files_without_record": sum(p.startswith("jobs/") and p not in known for p in seen),
        "records_without_file": sum(r["deleted_at"] is None and p not in seen for p, r in known.items()),
    }


def run(conn: Conn, s: Settings, store: Storage, limit: int = 100, mail: Mail | None = None) -> dict[str, Any]:
    sync_policy(conn)
    archived = archive.run(conn, s, store, mail)
    rows = conn.execute(
        "select variant_id, policy, files_stored, bytes_stored from cv_packs where delete_state = 'DUE' order by due_at, variant_id limit %s",
        (limit,),
    ).fetchall()
    conn.commit()
    due: dict[str, Any] = {"packs": len(rows), "files": sum(r["files_stored"] for r in rows), "by_policy": {}}
    for r in rows:
        due["by_policy"][r["policy"].lower()] = due["by_policy"].get(r["policy"].lower(), 0) + 1
    deleted, errors = {"packs": 0, "files": 0, "bytes": 0}, 0
    delete = s.cv_delete and not s.dry_run
    for r in rows if delete else []:
        try:
            files, size = _delete(conn, store, r["variant_id"])
            conn.commit()
            deleted["packs"] += bool(files)
            deleted["files"] += files
            deleted["bytes"] += size
        except Exception as exc:  # the record still says "stored", so the next run tries again
            conn.rollback()
            errors += 1
            log("cleanup", "failed", entity_id=r["variant_id"], error_code=error_code(exc))
    storage = measure(conn, store)
    totals = one(conn, "select * from cv_lifecycle_totals")
    if errors:
        raise RuntimeError("CLEANUP_INCOMPLETE")
    return {
        "mode": "DELETE" if delete else "WOULD_DELETE",
        "due": due,
        "deleted": deleted,
        "archive": archived,
        "totals": totals,
        "storage": storage,
    }


def storage_test(store: Storage) -> dict[str, str]:
    """Real deletion on the real bucket, with one invented file in a folder of its own. No pack is involved."""
    folder = f"selftest/{uuid.uuid4().hex}"
    path, raw = f"{folder}/synthetic.pdf", b"%PDF-1.4 synthetic %%EOF"
    others = store.sizes("")
    out = {}
    try:
        store.put(path, raw, "application/pdf")
        out["stored and listed with its size"] = store.sizes(folder) == {path: len(raw)}
        out["read back unchanged"] = store.get(path) == raw
    finally:
        store.delete(path)
    out["deleted"] = store.sizes(folder) == {}
    store.delete(path)
    out["deleting it again is no error"] = True
    out["every other file is still there"] = store.sizes("") == others
    return {k: "PASS" if v else "FAIL" for k, v in out.items()}


def status(conn: Conn) -> dict[str, Any]:
    """Counts and codes only: this ends up in public logs."""
    return {
        "totals": one(conn, "select * from cv_lifecycle_totals"),
        "packs": conn.execute(
            """select policy, delete_state, coalesce(protected_by, '') as protected_by, archive_state, count(*) as packs, sum(files_stored)::int as files, sum(files_missing)::int as files_missing,
                 min(due_at)::text as next_due, bool_and(can_be_made_again) as can_be_made_again from cv_packs group by 1, 2, 3, 4 order by 1, 2, 3, 4"""
        ).fetchall(),
        "keep_hours": {
            r["policy"]: r["keep_hours"] for r in conn.execute("select * from cv_retention order by policy").fetchall()
        },
        "storage": conn.execute(
            "select distinct on (area) area, files, bytes, measured_at::text from storage_samples order by area, id desc"
        ).fetchall(),
    }
