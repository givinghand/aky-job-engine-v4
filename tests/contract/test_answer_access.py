"""The central answer bank in scoring, and the narrow way an operator reads the values one form needs."""

from __future__ import annotations

import json

import pytest
from test_batches import Machine, jobs, secret  # noqa: F401 - fixtures

from aky_job_engine import database as db
from aky_job_engine.pipelines import channels, classify
from aky_job_engine.settings import ROOT, Settings
from operators.core.browser_portal import BrowserPortalSubmitter, BrowserUnavailable
from operators.core.config import OperatorMode
from operators.core.pdf_upload import generate_synthetic_v18_sized_pdf, prepare_in_memory_pdf
from operators.core.synthetic_portal import SyntheticPortalServer
from operators.core.workflow import PortalSubmissionRequest

pytestmark = pytest.mark.requires_postgres
PERMIT = "work_authorization_outside_turkiye"


def answer(conn, key, value, scope="default"):
    conn.execute("select save_scoped_answer(%s, %s, %s)", (key, value, scope))
    conn.commit()


def foreign_posting(conn):
    conn.execute("insert into sources (id, type, base_url) values ('ans-src', 'manual', 'https://ans.example')")
    cid = db.scalar(conn, "insert into companies (legal_name, name_key) values ('Abroad Co', 'abroad co') returning id")
    job = db.scalar(
        conn,
        """insert into job_postings (company_id, source_id, external_id, url, apply_url, canonical_hash, title,
             description, description_hash, location, status)
           values (%s, 'ans-src', '1', 'https://ans.example/1', 'https://ans.example/1', 'a1', 'Project Controls Lead',
             %s, 'd', 'Berlin, Germany', 'NORMALIZED') returning id""",
        (cid, "EPC project controls, planning and cost control for data center construction. " * 10),
    )
    conn.commit()
    return job


def flags(conn, job):
    return db.scalar(conn, "select flags from job_scores where job_id = %s order by evaluated_at desc limit 1", (job,))


def test_an_answer_from_the_panel_is_used_by_the_scoring(conn, monkeypatch):
    monkeypatch.setenv("SEARCH_AREAS", "EU")
    channels.sync_answers(conn)
    job = foreign_posting(conn)
    classify.run(conn)
    assert "WORK_AUTHORIZATION_UNCLEAR" in flags(conn, job)

    answer(conn, PERMIT, "Synthetic: UK permit only", "country:UK")  # another region says nothing about this one
    classify.run(conn)
    assert "WORK_AUTHORIZATION_UNCLEAR" in flags(conn, job)

    answer(conn, PERMIT, "Synthetic: EU Blue Card needed", "country:EU")
    classify.run(conn)
    assert "WORK_AUTHORIZATION_UNCLEAR" not in flags(conn, job)
    assert "WORK_AUTHORIZATION_QUESTION" in flags(conn, job)


def test_the_operator_reads_only_what_is_asked_for_the_job_it_holds(jobs, secret):  # noqa: F811
    m = Machine(jobs, secret)
    channels.sync_answers(jobs)
    answer(jobs, "notice_period", "Synthetic: 30 days")
    answer(jobs, "salary_expectation", "Synthetic: general")
    answer(jobs, "salary_expectation", "Synthetic: Turkiye", "country:TR")
    answer(jobs, "relocation", "Synthetic: never asked for")
    batch = m.open()
    item = batch["items"][0]
    held = m.take(batch, item)
    path = f"/v3/jobs/{item['job_id']}/answers"

    status, body = m.post(path, **held, keys=["notice_period", "salary_expectation", "visa_sponsorship_needed"])
    assert status == 200, body
    assert body["answers"] == {"notice_period": "Synthetic: 30 days", "salary_expectation": "Synthetic: Turkiye"}
    log = json.dumps(db.scalar(jobs, "select safe_metadata from audit_log where event_code = 'ANSWERS_READ'"))
    assert "notice_period" in log and "Synthetic" not in log

    assert m.post(path, **held, keys=[])[0] == 422
    assert m.post(path, **held, keys=["a", "b", "c", "d", "e", "f"])[0] == 422
    assert m.post(path, **(held | {"fencing_token": 0}), keys=["notice_period"])[0] == 409
    other = batch["items"][1]["job_id"]
    assert m.post(f"/v3/jobs/{other}/answers", **held, keys=["notice_period"])[0] == 409
    assert m.do(item, "release", held, reason="NOT_STARTED")[0] == 200
    assert m.post(path, **held, keys=["notice_period"])[0] == 409


def test_a_form_gets_the_approved_value_and_stops_without_it():
    """Synthetic portal on this machine: the value arrives in the field unchanged."""
    question = "What is your notice period?"
    with SyntheticPortalServer() as portal:
        portal.state.questions["7"] = [{"label": question, "required": True}]
        portal.state.questions["8"] = [{"label": question, "required": True}]
        pdf = prepare_in_memory_pdf("cv.pdf", generate_synthetic_v18_sized_pdf())

        def request(job, values):
            return PortalSubmissionRequest(
                job_id=job, application_id=job, platform="synthetic_portal", apply_url=f"/apply/{job}",
                mode=OperatorMode.DRY_RUN, cv_pdf=pdf, cover_letter_pdf=None,
                answers={"notice_period": "APPROVED"}, answer_values=lambda _keys: values,
            )  # fmt: skip

        try:
            with BrowserPortalSubmitter(portal.base_url) as browser:
                done = browser.submit(request(7, {"notice_period": "Synthetic: 30 days"}))
                stopped = browser.submit(request(8, {}))
        except BrowserUnavailable:
            pytest.skip("no browser on this machine")
        assert done.outcome == "APPLIED_CONFIRMED", done
        assert "Synthetic: 30 days" in json.dumps(portal.state.receipts)
        assert stopped.outcome == "WAITING_USER"
        assert stopped.questions[0]["key"] == "notice_period" and not stopped.submitted_attempt_started


def test_the_new_route_is_gone_after_a_rollback(conn):
    conn.execute((ROOT / "supabase/rollback/0022_desktop_and_dashboard_readiness.sql").read_text())
    conn.commit()
    assert not db.scalar(conn, "select to_regprocedure('aky.bridge_before_answers(text,text,text,jsonb,jsonb,text)')")
    assert db.scalar(
        conn, "select has_function_privilege('aky_bridge', 'aky.bridge(text,text,text,jsonb,jsonb,text)', 'execute')"
    )
    assert db.migrate(Settings(database_url=conn.info.dsn)) == ["0022_desktop_and_dashboard_readiness"]
