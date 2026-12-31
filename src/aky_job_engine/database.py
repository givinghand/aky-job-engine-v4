from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import psycopg
import psycopg.conninfo
from psycopg.rows import dict_row

from .settings import ROOT, Settings

Conn = psycopg.Connection[dict[str, Any]]


class ConfigurationError(RuntimeError):
    pass


@contextmanager
def connect(settings: Settings | None = None) -> Iterator[Conn]:
    s = settings or Settings()
    if not s.database_url:
        raise ConfigurationError("DATABASE_URL_MISSING")
    # prepare_threshold=None keeps the connection usable through Supabase's transaction pooler.
    conn = psycopg.connect(
        s.database_url,
        row_factory=dict_row,
        prepare_threshold=None,
        connect_timeout=15,
        application_name="aky-job-engine",
    )
    try:
        conn.execute("set search_path = aky")
        conn.commit()
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def reachable(s: Settings) -> str:
    """Proves that the address and password work. Read-only: it creates and changes nothing.

    Returns a code that names what to correct. The server's own message can hold the address, so it is never returned."""
    try:
        parts = psycopg.conninfo.conninfo_to_dict(s.database_url)
    except psycopg.ProgrammingError:
        return "ADDRESS_NOT_READABLE"  # usually a character in the password that needs URL encoding
    host, user, password = (str(parts.get(k) or "") for k in ("host", "user", "password"))
    if "YOUR" in password or password[:1] in "[<" or password[-1:] in ("]", ">"):
        return "PASSWORD_PLACEHOLDER_LEFT" if password else "PASSWORD_MISSING"
    if host.startswith("db.") and host.endswith(".supabase.co"):
        return "DIRECT_ADDRESS_NEEDS_SESSION_POOLER"
    if host.endswith("pooler.supabase.com") and not user.startswith("postgres."):
        return "PROJECT_REF_MISSING_IN_USER"
    if host.endswith(".supabase.com") and not host.endswith(".pooler.supabase.com"):
        return "HOST_NOT_THE_POOLER"
    try:
        with psycopg.connect(s.database_url, connect_timeout=15, prepare_threshold=None) as conn:
            conn.read_only = True
            conn.execute("select 1")
        return "OK"
    except psycopg.Error as exc:
        text = str(exc).lower()
        for sign, code in (
            ("password authentication failed", "PASSWORD_REJECTED"),
            ("tenant or user not found", "PROJECT_OR_REGION_WRONG"),
            ("circuit breaker", "TOO_MANY_FAILED_LOGINS_WAIT"),
            ("could not translate host", "HOST_NOT_FOUND"),
            ("failed to resolve host", "HOST_NOT_FOUND"),
            ("timeout", "TIMEOUT"),
            ("network is unreachable", "NETWORK_UNREACHABLE"),
            ("ssl", "SSL_ERROR"),
        ):
            if sign in text:
                known = host.endswith(".pooler.supabase.com")
                return code if code != "HOST_NOT_FOUND" or known else "ADDRESS_AFTER_THE_PASSWORD_IS_WRONG"
        return f"FAILED_{type(exc).__name__.upper()}"


def migrate(settings: Settings | None = None) -> list[str]:
    s = settings or Settings()
    applied: list[str] = []
    if not s.database_url:
        raise ConfigurationError("DATABASE_URL_MISSING")
    with psycopg.connect(s.database_url, prepare_threshold=None) as conn:
        conn.execute("select pg_advisory_xact_lock(824501)")
        conn.execute("create schema if not exists aky")
        conn.execute(
            "create table if not exists aky.schema_migrations (version text primary key, checksum text not null, applied_at timestamptz not null default now())"
        )
        conn.execute("alter table aky.schema_migrations enable row level security")
        done: dict[str, str] = {r[0]: r[1] for r in conn.execute("select version, checksum from aky.schema_migrations")}
        for path in sorted((ROOT / "supabase" / "migrations").glob("*.sql")):
            sql = path.read_text(encoding="utf-8")
            digest = hashlib.sha256(sql.encode()).hexdigest()
            if path.stem in done:
                if done[path.stem] != digest:
                    raise ConfigurationError(f"MIGRATION_CHANGED:{path.stem}")
                continue
            conn.execute(sql.encode())
            conn.execute("insert into aky.schema_migrations (version, checksum) values (%s, %s)", (path.stem, digest))
            applied.append(path.stem)
    return applied


def one(conn: Conn, sql: str, params: Any = ()) -> dict[str, Any]:
    row = conn.execute(sql.encode(), params).fetchone()
    if row is None:
        raise LookupError("ROW_NOT_FOUND")
    return row


def scalar(conn: Conn, sql: str, params: Any = ()) -> Any:
    row = conn.execute(sql.encode(), params).fetchone()
    return None if row is None else next(iter(row.values()))


def audit(
    conn: Conn, entity: str, entity_id: Any, code: str, meta: dict[str, Any] | None = None, actor: str = "engine"
) -> None:
    conn.execute(
        "insert into audit_log (entity_type, entity_id, event_code, safe_metadata, actor) values (%s,%s,%s,%s,%s)",
        (entity, str(entity_id), code, json.dumps(meta or {}), actor),
    )
