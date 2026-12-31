from __future__ import annotations

import json

import demo
import httpx
import psycopg
import pytest

from aky_job_engine import database as db
from aky_job_engine.models import Posting
from aky_job_engine.pipelines import career_source as cs
from aky_job_engine.pipelines import classify, discover, registry, submit, tailor
from aky_job_engine.settings import data


def test_loading_twice_changes_nothing(conn, monkeypatch):
    assert registry.load(conn) == {"new": 4, "changed": 0, "same": 0}
    assert registry.load(conn) == {"new": 0, "changed": 0, "same": 4}
    rows = conn.execute("select catalog_id, priority, hiring_company_id from company_registry").fetchall()
    assert len({r["catalog_id"] for r in rows}) == 4 and not any(r["hiring_company_id"] for r in rows)
    assert sum(r["priority"] == "P0" for r in rows) == 1
    first = {**data("company_registry")[0], "name": "Woodgrove New"}
    real = registry.data
    monkeypatch.setattr(registry, "data", lambda n: [first] if n == "company_registry" else real(n))
    assert registry.load(conn) == {"new": 0, "changed": 1, "same": 0}
    assert db.scalar(conn, "select count(*) from company_registry") == 4


def test_every_entry_was_checked_and_no_address_is_invented():
    checks = {r["catalog_id"]: r for r in data("registry_verification")}
    assert set(checks) == {r["catalog_id"] for r in data("company_registry")}
    for r in checks.values():
        assert r["checked_at"] and r["source_status"] in ("OK", "NO_JOBS", "ERROR", "POLICY_BLOCKED", "UNVERIFIED")
        if r["source_status"] in ("ERROR", "POLICY_BLOCKED"):
            assert not r["jobs_url"] and not r["listed"]


TEXT = "Contract administration, FIDIC and cost control for industrial construction projects in Istanbul. " * 5


def test_a_company_that_refuses_cvs_by_mail_gets_none(conn, settings):
    registry.load(conn)
    discover.sync_registry(conn)
    text = TEXT + "Please send your CV to hr@adatum.example."
    for name in ("Adatum Türkiye", "Adatumluk Yapı"):
        link = f"https://x.example/{len(name)}"
        discover.store(conn, Posting("manual:owner", name, name, "Contracts Manager", link, link, "Istanbul", text))
    classify.run(conn)
    tailor.run(conn, settings)
    submit.run(conn, settings)
    states = {r["legal_name"]: r["state"] for r in conn.execute("select legal_name, state from applications a join companies c on c.id = a.company_id")}  # fmt: skip
    assert states["Adatum Türkiye"] == "MANUAL_ONLY" and states["Adatumluk Yapı"] == "APPLIED_CONFIRMED"
    demo.owner_applies(conn)
    app = db.one(
        conn,
        "select a.id, a.company_id from applications a join companies c on c.id = a.company_id where legal_name = 'Adatum Türkiye'",
    )
    contact = db.scalar(conn, "insert into contacts (company_id, work_email_encrypted, email_hash, verification_status, source) values (%s,'x','x','SYNTHETIC','t') returning id", (app["company_id"],))  # fmt: skip
    with pytest.raises(psycopg.errors.RaiseException, match="REFUSED_BY_COMPANY"):
        conn.execute("insert into outreach (application_id, contact_id, dry_run, subject, body_encrypted, template_hash, state) values (%s,%s,true,'s','b','h','SENDING')", (app["id"], contact))  # fmt: skip
    conn.rollback()


def test_different_requisitions_stay_two_jobs(conn):
    discover.sync_registry(conn)
    for ref in ("R1", "R2"):
        link = f"https://x.example/{ref}"
        p = Posting("manual:owner", ref, "Demo", "Contracts Manager", link, link, "Istanbul", TEXT, requisition_id=ref)
        assert discover.store(conn, p) == "new"
    classify.run(conn)
    assert db.scalar(conn, "select count(*) from job_postings where status = 'REVIEW_REQUIRED'") == 1  # a person looks


def web(pages):
    def answer(q):
        hit = pages.get(str(q.url), (404, ""))
        return httpx.Response(hit[0], text=hit[1])

    return httpx.Client(transport=httpx.MockTransport(answer))


def test_a_refusing_site_is_left_alone():
    for status in (401, 403, 429):
        out = cs.read("https://a.example/careers", web({"https://a.example/careers": (status, "")}))
        assert (out.page_status, out.reason, out.jobs_url) == ("POLICY_BLOCKED", f"HTTP_{status}", "")
    rules = {
        "https://a.example/robots.txt": (200, "User-agent: *\nDisallow: /"),
        "https://a.example/careers": (200, "x"),
    }
    assert cs.read("https://a.example/careers", web(rules)).reason == "ROBOTS_TXT"


def test_an_open_board_is_recognised_and_a_gone_page_falls_back_to_the_front():
    page = '<a href="https://boards.greenhouse.io/demo/jobs/1">Open positions</a>'
    out = cs.read("https://a.example/careers", web({"https://a.example/careers": (200, page)}))
    assert out.systems["greenhouse"] == "demo"
    front = {"https://a.example/": (200, '<a href="/careers">Careers</a>'), "https://a.example/careers": (200, page)}
    out = cs.read("https://a.example/old", web(front))
    assert out.page_status == "OK" and "FRONT_PAGE_USED" in out.reason
    assert json.dumps(out.systems) == '{"greenhouse": "demo"}'
