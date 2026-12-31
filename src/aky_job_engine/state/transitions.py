from __future__ import annotations

from typing import Any

from ..database import Conn, audit

APPLICATION: dict[str, set[str]] = {
    "TAILORING": {"DOCUMENTS_READY", "DOCUMENTS_FAILED", "CLOSED"},
    "DOCUMENTS_FAILED": {"TAILORING", "CLOSED"},
    "DOCUMENTS_READY": {"TAILORING", "WAITING_USER_ANSWER", "SUBMIT_READY", "MANUAL_ONLY", "CLOSED"},
    "WAITING_USER_ANSWER": {"TAILORING", "SUBMIT_READY", "MANUAL_ONLY", "SUBMITTED_UNVERIFIED", "CLOSED"},
    "SUBMIT_READY": {"SUBMITTING", "MANUAL_ONLY", "CLOSED"},
    "SUBMITTING": {"SUBMITTED_UNVERIFIED", "SUBMISSION_FAILED", "SUBMIT_READY"},
    "SUBMITTED_UNVERIFIED": {"APPLIED_CONFIRMED", "SUBMISSION_FAILED"},
    "SUBMISSION_FAILED": {"SUBMIT_READY", "MANUAL_ONLY", "CLOSED"},
    "MANUAL_ONLY": {"TAILORING", "SUBMITTED_UNVERIFIED", "CLOSED"},
    "APPLIED_CONFIRMED": {"CLOSED"},
    "CLOSED": set(),
}
OUTREACH: dict[str, set[str]] = {
    "OUTREACH_READY": {"SENDING", "BLOCKED", "CLOSED"},
    "SENDING": {"OUTREACH_SENT", "SEND_UNCERTAIN", "OUTREACH_READY", "BLOCKED"},
    "SEND_UNCERTAIN": {"OUTREACH_SENT", "OUTREACH_READY", "BLOCKED"},
    "OUTREACH_SENT": {"RESPONSE_RECEIVED", "FOLLOWUP_DUE", "CLOSED"},
    "FOLLOWUP_DUE": {"RESPONSE_RECEIVED", "CLOSED"},
    "RESPONSE_RECEIVED": {"CLOSED"},
    "BLOCKED": {"OUTREACH_READY", "CLOSED"},
    "CLOSED": set(),
}
_COLUMNS = {
    "applications": {"receipt_id", "confirmation_source", "submitted_at", "cv_variant_id"},
    "outreach": {"gmail_message_id", "thread_id", "sent_at"},
}


class IllegalTransition(RuntimeError):
    pass


def transition(conn: Conn, table: str, row_id: int, new: str, **columns: Any) -> None:
    rules = {"applications": APPLICATION, "outreach": OUTREACH}[table]
    if set(columns) - _COLUMNS[table]:
        raise ValueError("COLUMN_NOT_ALLOWED")
    row = conn.execute(f"select state from {table} where id = %s for update".encode(), (row_id,)).fetchone()  # noqa: S608
    if row is None:
        raise LookupError("ROW_NOT_FOUND")
    old = row["state"]
    if new not in rules[old]:
        raise IllegalTransition(f"ILLEGAL_TRANSITION:{old}>{new}")
    sets = ", ".join(["state = %s", *(f"{c} = %s" for c in columns)])
    if table == "applications":
        sets += ", updated_at = now()"
    conn.execute(f"update {table} set {sets} where id = %s".encode(), (new, *columns.values(), row_id))  # noqa: S608
    audit(conn, table, row_id, "STATE", {"from": old, "to": new})
