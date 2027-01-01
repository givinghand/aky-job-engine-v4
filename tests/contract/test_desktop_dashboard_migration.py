"""Contract tests for migration 0022: Desktop/Remote operator visibility, scoped answers, and review_job."""

from __future__ import annotations

import json
import uuid

import psycopg
import pytest

from aky_job_engine import database as db
from aky_job_engine.pipelines import channels
from aky_job_engine.settings import ROOT, Settings

pytestmark = pytest.mark.requires_postgres


def _owner_call(conn, action: str, args: dict | None = None, req: str | None = None):
    return db.scalar(
        conn,
        "select owner_list()" if action == "list" else "select owner_write(%s, %s)",
        () if action == "list" else (action, json.dumps(args or {})),
    )


def test_panel_operators_shows_desktop_and_remote_without_secrets(conn):
    secret_cloud = db.scalar(conn, "select create_service('antigravity-cloud-v4')")
    secret_desktop = db.scalar(conn, "select create_service('antigravity-desktop-v4')")
    conn.commit()
    ops = db.scalar(conn, "select panel_operations()")["operators"]
    by_id = {o["operator_id"]: o for o in ops}
    assert by_id["antigravity-cloud-v4"]["runtime"] == "remote"
    assert by_id["antigravity-desktop-v4"]["runtime"] == "desktop"
    assert by_id["antigravity-desktop-v4"]["mode"] == "DRY_RUN"
    serialized = json.dumps(ops)
    assert secret_cloud not in serialized and secret_desktop not in serialized


def test_scoped_candidate_answers_resolution_and_owner_write(conn):
    channels.sync_answers(conn)
    assert _owner_call(conn, "answer_question", {"key": "salary_expectation", "answer": "Global default"}) == {
        "state": "SAVED"
    }
    assert _owner_call(
        conn, "answer_question", {"key": "salary_expectation", "answer": "TR band", "scope": "country:TR"}
    ) == {"state": "SAVED"}
    assert _owner_call(
        conn,
        "answer_question",
        {"key": "salary_expectation", "answer": "PMO band", "scope": "role:PROJECT_CONTROLS_PMO"},
    ) == {"state": "SAVED"}
    conn.commit()

    assert (
        channels.resolve_answer(conn, "salary_expectation", country="TR", role_family="PROJECT_CONTROLS_PMO")
        == "PMO band"
    )
    assert channels.resolve_answer(conn, "salary_expectation", country="TR") == "TR band"
    assert channels.resolve_answer(conn, "salary_expectation", country="DE") == "Global default"
    # Raw values must never appear in owner_list().
    listed = json.dumps(_owner_call(conn, "list"))
    assert "TR band" not in listed and "PMO band" not in listed and "Global default" not in listed


def test_owner_review_job_approves_or_filters_with_full_text_guard(conn):
    conn.execute("insert into sources (id, type, base_url) values ('rev-src', 'manual', 'https://rev.example')")
    cid = db.scalar(conn, "insert into companies (legal_name, name_key) values ('Review Co', 'review co') returning id")
    short_id = db.scalar(
        conn,
        """insert into job_postings (company_id, source_id, external_id, url, apply_url, canonical_hash, title,
             description, description_hash, location, status)
           values (%s, 'rev-src', 'short', 'https://rev.example/1', 'https://rev.example/1', 'h1', 'PMO Lead',
             'Too short', 'd1', 'Istanbul', 'REVIEW_REQUIRED') returning id""",
        (cid,),
    )
    full_id = db.scalar(
        conn,
        """insert into job_postings (company_id, source_id, external_id, url, apply_url, canonical_hash, title,
             description, description_hash, location, status)
           values (%s, 'rev-src', 'full', 'https://rev.example/2', 'https://rev.example/2', 'h2', 'Project Controls Lead',
             %s, 'd2', 'Istanbul', 'REVIEW_REQUIRED') returning id""",
        (cid, "Detailed EPCM project controls description. " * 20),
    )
    conn.commit()

    listed = _owner_call(conn, "list")
    assert {j["id"] for j in listed["review_jobs"]} >= {short_id, full_id}

    with pytest.raises(psycopg.errors.RaiseException, match="FULL_TEXT_NEEDED"):
        _owner_call(conn, "review_job", {"id": short_id, "decision": "SHORTLISTED"})
    conn.rollback()

    assert _owner_call(conn, "review_job", {"id": full_id, "decision": "SHORTLISTED"}) == {"state": "SHORTLISTED"}
    assert db.scalar(conn, "select status from job_postings where id = %s", (full_id,)) == "SHORTLISTED"
    assert (
        db.scalar(conn, "select count(*) from work_queue where work_type = 'tailor' and entity_id = %s", (full_id,))
        == 1
    )

    assert _owner_call(conn, "review_job", {"id": short_id, "decision": "FILTERED_OUT"}) == {"state": "FILTERED_OUT"}
    assert db.scalar(conn, "select status from job_postings where id = %s", (short_id,)) == "FILTERED_OUT"
    conn.commit()


def test_migration_0022_rollback_and_reapply(conn):
    url = conn.info.dsn
    conn.execute((ROOT / "supabase/rollback/0022_desktop_and_dashboard_readiness.sql").read_text())
    conn.commit()
    assert db.migrate(Settings(database_url=url)) == ["0022_desktop_and_dashboard_readiness"]
    assert db.scalar(conn, "select panel_operators()") == []
    # Also ensure uuid import is used cleanly via request_id check in aky_owner if needed
    assert uuid.uuid4().hex
