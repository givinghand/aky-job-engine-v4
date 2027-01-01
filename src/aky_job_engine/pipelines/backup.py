"""Logical backup that does not depend on the pg_dump version. Always encrypted."""

from __future__ import annotations

import gzip
import hashlib
import json
import os
from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from psycopg import sql

from ..database import Conn
from ..security.crypto import fernet

SKIP = {"schema_migrations"}


def _key(name: str = "BACKUP_ENCRYPTION_KEY") -> Fernet:
    if not os.environ.get(name):
        raise RuntimeError("BACKUP_ENCRYPTION_KEY_MISSING")
    return fernet(os.environ[name], name)


def _tables(conn: Conn) -> list[str]:
    """Parents before children, following foreign keys."""
    names = [
        r["tablename"]
        for r in conn.execute("select tablename from pg_tables where schemaname = 'aky' order by tablename")
        if r["tablename"] not in SKIP
    ]
    deps: dict[str, set[str]] = {n: set() for n in names}
    for r in conn.execute("""select c.relname as child, p.relname as parent from pg_constraint k join pg_class c on c.oid = k.conrelid
            join pg_class p on p.oid = k.confrelid where k.contype = 'f' and k.connamespace = 'aky'::regnamespace"""):
        if r["child"] != r["parent"]:
            deps[r["child"]].add(r["parent"])
    out: list[str] = []
    while deps:
        ready = sorted(n for n, d in deps.items() if d <= set(out))
        if not ready:
            raise RuntimeError("FOREIGN_KEY_CYCLE")
        out += ready
        for n in ready:
            del deps[n]
    return out


def dump(conn: Conn) -> dict[str, Any]:
    conn.commit()
    conn.execute("set transaction isolation level repeatable read")
    tables = {}
    for t in _tables(conn):
        rows = conn.execute(
            sql.SQL("select row_to_json(x)::text as r from aky.{} x").format(sql.Identifier(t))
        ).fetchall()
        tables[t] = sorted(r["r"] for r in rows)
    versions = [r["version"] for r in conn.execute("select version from aky.schema_migrations order by version")]
    conn.commit()
    return {"versions": versions, "tables": tables, "sha256": checksum(tables)}


def checksum(tables: dict[str, list[str]]) -> str:
    return hashlib.sha256(json.dumps(tables, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def seal(content: dict[str, Any]) -> bytes:
    return _key().encrypt(gzip.compress(json.dumps(content, ensure_ascii=False).encode(), mtime=0))


def unseal(raw: bytes) -> dict[str, Any]:
    try:
        content = json.loads(gzip.decompress(_key().decrypt(raw)))
    except InvalidToken:
        raise RuntimeError("BACKUP_KEY_WRONG_OR_FILE_DAMAGED") from None
    if checksum(content["tables"]) != content["sha256"]:
        raise RuntimeError("BACKUP_CHECKSUM_MISMATCH")
    return content


def restore(conn: Conn, content: dict[str, Any]) -> dict[str, int]:
    """Only into a freshly migrated, empty schema. It never overwrites data."""
    have = [r["version"] for r in conn.execute("select version from aky.schema_migrations order by version")]
    if not set(content["versions"]) <= set(have):
        raise RuntimeError("SCHEMA_OLDER_THAN_BACKUP")
    if (
        conn.execute("select 1 from aky.companies limit 1").fetchone()
        or conn.execute("select 1 from aky.audit_log limit 1").fetchone()
    ):
        raise RuntimeError("TARGET_NOT_EMPTY")
    conn.execute("delete from aky.automation_state")
    conn.execute("delete from aky.schedule_config")
    conn.execute("delete from aky.motors")
    conn.execute("delete from aky.cv_retention")
    if "daily_settings" in content["tables"]:
        conn.execute("delete from aky.daily_settings")
    if "platform_health" in content["tables"]:  # a backup from before the two worlds: its rows are simulation state
        content["tables"]["platform_health_worlds"] = content["tables"].pop("platform_health")
        content["tables"]["platform_health_worlds"] = [
            json.dumps(json.loads(r) | {"dry_run": True}) for r in content["tables"]["platform_health_worlds"]
        ]
    if "platform_health_worlds" in content["tables"]:
        conn.execute("delete from aky.platform_health_worlds")
    counts = {}
    # The guard checks live transitions; restored rows were checked when they were written.
    conn.execute("alter table aky.outreach disable trigger outreach_guard")
    conn.execute("alter table aky.applications disable trigger mirror_application")  # its rows come from the backup
    for t in ("sources", "career_checks"):  # their history comes from the backup, too
        conn.execute(sql.SQL("alter table aky.{} disable trigger note_source_event").format(sql.Identifier(t)))
    for t in _tables(conn):
        rows = content["tables"].get(t, [])
        # Self references (duplicate_of) point to lower ids, so insert in id order.
        ordered = sorted(rows, key=lambda r: json.loads(r).get("id") or 0)
        ident = sql.Identifier(t)
        with conn.cursor() as cur:
            cur.executemany(
                sql.SQL(
                    "insert into aky.{0} overriding system value select * from json_populate_record(null::aky.{0}, %s::json)"
                ).format(ident),
                [(r,) for r in ordered],
            )
        counts[t] = len(rows)
        for c in conn.execute(
            "select column_name from information_schema.columns where table_schema = 'aky' and table_name = %s and is_identity = 'YES'",
            (t,),
        ).fetchall():
            col = sql.Identifier(c["column_name"])
            conn.execute(
                sql.SQL(
                    "select setval(pg_get_serial_sequence({}, {}), greatest(coalesce(max({}), 0), 1), max({}) is not null) from aky.{}"
                ).format(sql.Literal(f"aky.{t}"), sql.Literal(c["column_name"]), col, col, ident)
            )
    conn.execute("alter table aky.outreach enable trigger outreach_guard")
    conn.execute("alter table aky.applications enable trigger mirror_application")
    for t in ("sources", "career_checks"):
        conn.execute(sql.SQL("alter table aky.{} enable trigger note_source_event").format(sql.Identifier(t)))
    # A claim after the restore must still get a higher number than every claim before it.
    conn.execute(
        "select setval('aky.fencing_seq', (select coalesce(max(fencing_token), 0) + 1 from (select fencing_token from aky.job_leases union all select fencing_token from aky.submissions) x))"
    )
    conn.commit()
    if dump(conn)["sha256"] != content["sha256"]:
        raise RuntimeError("RESTORE_VERIFICATION_FAILED")
    return counts
