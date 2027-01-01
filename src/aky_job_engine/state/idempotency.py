"""Durable queue and outbox. A side effect whose result is unknown is never repeated, only reconciled."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ..database import Conn, scalar
from ..log import error_code, log

MAX_ATTEMPTS = 5


class DefiniteFailure(RuntimeError):
    """The provider certainly did not perform the action, so a retry is safe."""


def enqueue(conn: Conn, work_type: str, entity_id: int) -> bool:
    return (
        conn.execute(
            """insert into work_queue (work_type, entity_id) values (%s, %s) on conflict (work_type, entity_id) do update
           set state = 'PENDING', run_after = now(), retry_count = 0 where work_queue.state = 'DONE'""",
            (work_type, entity_id),
        ).rowcount
        == 1
    )


def lease(conn: Conn, work_type: str, n: int = 10, seconds: int = 600) -> list[dict[str, Any]]:
    """Take ready rows, including rows whose worker died. Commits so no transaction spans the work."""
    rows = conn.execute(
        """update work_queue set state = 'LEASED', lease_until = now() + make_interval(secs => %s), retry_count = retry_count + 1
           where id in (select id from work_queue where work_type = %s and run_after <= now()
                        and (state = 'PENDING' or (state = 'LEASED' and lease_until < now()))
                        order by run_after, id limit %s for update skip locked)
           returning *""",
        (seconds, work_type, n),
    ).fetchall()
    conn.commit()
    return rows


def finish(conn: Conn, work_id: int) -> None:
    conn.execute(
        "update work_queue set state = 'DONE', lease_until = null, last_error_code = null where id = %s", (work_id,)
    )


def fail(conn: Conn, work: dict[str, Any], exc: BaseException) -> None:
    conn.execute(
        """update work_queue set state = case when retry_count >= %s then 'DEAD' else 'PENDING' end, lease_until = null,
           run_after = now() + make_interval(secs => 300 * power(2, retry_count) * (0.8 + random() * 0.4)), last_error_code = %s where id = %s""",
        (MAX_ATTEMPTS, error_code(exc), work["id"]),
    )


def side_effect(
    conn: Conn, action: str, entity_id: Any, key: str, dry_run: bool, fn: Callable[[], str]
) -> tuple[str, str | None]:
    """Run `fn` at most once per key. Returns (state, provider id)."""
    conn.execute(
        "insert into outbox (action, entity_id, idempotency_key, dry_run) values (%s,%s,%s,%s) on conflict do nothing",
        (action, str(entity_id), key, dry_run),
    )
    claimed = conn.execute(
        """update outbox set state = 'IN_FLIGHT', lease_until = now() + interval '10 minutes', attempts = attempts + 1, updated_at = now()
           where idempotency_key = %s and state in ('PENDING','RETRYABLE') returning attempts""",
        (key,),
    ).fetchone()
    conn.commit()
    if claimed is None:
        row = conn.execute(
            "select state, provider_message_id from outbox where idempotency_key = %s", (key,)
        ).fetchone()
        assert row is not None  # noqa: S101
        return row["state"], row["provider_message_id"]
    try:
        provider_id = fn()
    except DefiniteFailure as exc:
        state = "FAILED" if claimed["attempts"] >= MAX_ATTEMPTS else "RETRYABLE"
        _close(conn, key, state, None, error_code(exc))
        log("side_effect", "failed", action=action, entity_id=entity_id, error_code=error_code(exc))
        return state, None
    except Exception as exc:
        _close(conn, key, "UNCERTAIN", None, error_code(exc))
        log("side_effect", "uncertain", action=action, entity_id=entity_id, error_code=error_code(exc))
        return "UNCERTAIN", None
    _close(conn, key, "DONE", provider_id, None)
    return "DONE", provider_id


def _close(conn: Conn, key: str, state: str, provider_id: str | None, code: str | None) -> None:
    conn.execute(
        """update outbox set state = %s, provider_message_id = %s, last_error_code = %s, lease_until = null, updated_at = now()
           where idempotency_key = %s""",
        (state, provider_id, code, key),
    )
    conn.commit()


def expire_in_flight(conn: Conn) -> int:
    """A runner that died mid-call leaves IN_FLIGHT behind: the outcome is unknown."""
    return conn.execute(
        "update outbox set state = 'UNCERTAIN', last_error_code = 'RUNNER_LOST', updated_at = now() where state = 'IN_FLIGHT' and lease_until < now()"
    ).rowcount


def resolve(conn: Conn, key: str, provider_id: str | None) -> None:
    """Reconciliation verdict: found at the provider, or proven absent and safe to retry."""
    if scalar(conn, "select state from outbox where idempotency_key = %s", (key,)) != "UNCERTAIN":
        raise ValueError("NOT_UNCERTAIN")
    _close(conn, key, "DONE" if provider_id else "RETRYABLE", provider_id, None)
