"""Motor B over the bridge function: batch intake, document requests, the flow of a posting and the delivery list."""

from __future__ import annotations

import json
import uuid

import pytest

from aky_job_engine import database as db
from aky_job_engine.adapters.storage import storage
from aky_job_engine.pipelines import (
    classify,
    discover,
    intake,
    registry,
    source_delivery,
    source_import,
    submit,
    tailor,
)
from operators.core import platform

TEXT = "Project controls, cost control, budget, schedule and contract reporting in an office in Istanbul. " * 6
NOW = "2026-12-31T07:00:00Z"


def item(ident="1", **change):
    return {"source": "linkedin", "external_id": ident, "employer": f"Demo {ident}", "title": "Project Controls Manager",
            "location": "Istanbul, Türkiye", "url": f"https://jobs.demo.example/{ident}", "full_text": TEXT,
            "requirements": "Primavera P6", "language": "en", "assessment": "fits", "application_channel": "MANUAL",
            "observed_at": NOW} | change  # fmt: skip


@pytest.fixture
def call(conn):
    token = db.scalar(conn, "select issue_token('cloud', '{read,intake,pack}', 1)")
    conn.commit()

    def ask(method, path, body=None, use=token, key=None):
        query, body = (body or {"mode": "DRY_RUN"}, {}) if method == "GET" else ({}, body)
        out = db.scalar(conn, "select bridge(%s,%s,%s,%s,%s,%s)", (use, method, path, json.dumps(query), json.dumps(body), key or uuid.uuid4().hex))  # fmt: skip
        conn.commit()
        return out["status"], out["body"]

    return ask


def post(call, path, key=None, **body):
    return call("POST", path, {"mode": "DRY_RUN", "schema_version": "3.0"} | body, key=key)


def flow(call):
    return {i["external_id"]: i for i in call("GET", "/v3/flow")[1]["items"]}


def test_a_batch_takes_the_good_records_and_says_why_not_the_others(call, conn):
    status, out = post(
        call, "/v3/intake/batch", items=[item("1"), item("2", full_text="short"), item("3", language="")]
    )
    assert status == 202
    assert [(r["state"], r.get("error")) for r in out["items"]] == [
        ("ACCEPTED", None), ("REFUSED", "TEXT_TOO_SHORT"), ("REFUSED", "MISSING_LANGUAGE")]  # fmt: skip
    assert out["run"] == "NEXT_SCHEDULED_RUN"  # no hosted scheduler here
    assert db.scalar(conn, "select details->>'application_channel' from intake_inbox") == "MANUAL"


def test_the_flow_runs_from_intake_to_a_package(call, conn, settings):
    post(call, "/v3/intake/batch", items=[item()])
    assert flow(call)["1"]["state"] == "JD_READY"
    intake.drain(conn)
    assert "Primavera P6" in db.scalar(conn, "select description from job_postings")
    classify.run(conn)
    first = flow(call)["1"]
    assert (first["state"], first["decision"]) == ("SCORED", "SHORTLISTED")
    job = first["job_id"]
    assert call("GET", f"/v3/documents/{job}") == (409, {"error": "NOT_READY"})
    status, asked = post(call, "/v3/documents/request", job_ids=[job, 999999])
    assert [i["result"] for i in asked["items"]] == ["QUEUED", "UNKNOWN_JOB"]
    assert flow(call)["1"]["state"] == "CV_REQUESTED"
    tailor.run(conn, settings)
    assert flow(call)["1"]["state"] == "PACKAGE_READY"
    submit.hand_out(conn, settings)
    conn.commit()
    assert flow(call)["1"]["state"] == "MANUAL_HANDOFF"
    status, pack = call("GET", f"/v3/documents/{job}")
    assert status == 200 and (pack["job_id"], pack["revision"]) == (job, first["revision"])
    assert sorted(f["kind"] for f in pack["_files"]) == ["cover_letter_docx", "cover_letter_pdf", "cv_docx", "cv_pdf"]
    assert all(len(f["sha256"]) == 64 for f in pack["_files"])
    assert post(call, "/v3/documents/request", job_ids=[job])[1]["items"][0]["result"] == "ALREADY_READY"
    assert db.scalar(conn, "select count(*) from job_leases") == 0


def test_the_same_key_writes_once_and_rules_of_the_bridge_hold(call, conn):
    assert post(call, "/v3/intake/batch", key="batch-key-1", items=[item()])[0] == 202
    assert post(call, "/v3/intake/batch", key="batch-key-1", items=[item()])[0] == 202
    assert db.scalar(conn, "select count(*) from intake_inbox") == 1
    assert post(call, "/v3/intake/batch", key="batch-key-1", items=[item("2")])[0] == 409
    small = db.scalar(conn, "select issue_token('cloud', '{read}', 1)")
    assert call("POST", "/v3/intake/batch", {"mode": "DRY_RUN", "schema_version": "3.0", "items": [item()]}, use=small)[0] == 403  # fmt: skip
    assert call("GET", "/v3/flow", {"mode": "LIVE"}) == (403, {"error": "MODE_MISMATCH"})
    conn.execute("update automation_state set global_state = 'STOPPED'")
    assert post(call, "/v3/intake/batch", items=[item("3")]) == (403, {"error": "STOPPED"})
    assert call("GET", "/v3/flow")[0] == 200


def test_the_old_intake_shape_still_works_and_takes_the_new_platforms(call):
    status, out = post(call, "/v3/intake", source="glassdoor", url="https://jobs.demo.example/9", title="Planner",
                       employer="Demo", observed_at=NOW)  # fmt: skip
    assert status == 202 and out["state"] == "ACCEPTED"


def test_posting_files_are_read_and_checked(tmp_path):
    (tmp_path / "a.json").write_text(
        json.dumps({"items": [item("1", requirements=["P6", "EVM"]), item("2", title="")]})
    )
    (tmp_path / "b.json").write_text("no json")
    good, bad = platform.read_postings(tmp_path)
    assert [g["requirements"] for g in good] == ["- P6\n- EVM"]
    assert sorted(b["error"] for b in bad) == ["MISSING_TITLE", "NOT_READABLE_JSON"]
    assert [len(c) for c in platform.chunks([item(str(n)) for n in range(45)])] == [20, 20, 5]
    with pytest.raises(ValueError, match="repository"):
        platform.deliver(None, [], platform.REPOSITORY / "out")  # type: ignore[arg-type]


def company(cid, **change):
    return {"id": cid, "priority": "P0", "verification_status": "verified_live", "official_careers_page": None,
            "direct_job_listings_url": None, "turkey_careers_page": None, "subsidiary_career_portals": [],
            "ats_provider": "unknown", "listing_visibility_evidence": {"sample_job_url": None}} | change  # fmt: skip


def test_the_registry_file_becomes_sources_without_any_research(conn, settings):
    registry.load(conn)
    store = storage(settings)
    assert source_import.run(conn, store)["file"] == "NOT_DELIVERED"
    a, b, c = [
        r["catalog_id"] for r in conn.execute("select catalog_id from company_registry order by catalog_id limit 3")
    ]
    careers = "https://www.demo-a.example/careers"
    rows = [
        company(a, official_careers_page=careers, direct_job_listings_url="https://jobs.demo-a.example/search",
                turkey_careers_page="https://www.demo-a.example.tr/kariyer",
                subsidiary_career_portals=[
                    {"direct_job_listings_url": "https://demo.teamtailor.com/jobs", "ats_provider": "Teamtailor"},
                    {"direct_job_listings_url": "https://jobs.demo-a.example/other", "ats_provider": None},
                    {"direct_job_listings_url": "https://jobs.demo-a.example/job/123456", "ats_provider": None},
                    {"direct_job_listings_url": "https://www.kariyer.net/firma-profil/x", "ats_provider": None}]),
        company(b, direct_job_listings_url="https://job-boards.greenhouse.io/demoboard", ats_provider="Greenhouse"),
        company(c, direct_job_listings_url="https://jobs.demo-c.example/", verification_status=source_import.BLOCKED),
        company("AKY-999"),
    ]  # fmt: skip
    store.put(source_import.FILE, json.dumps({"companies": rows}).encode(), "application/json")
    out = source_import.run(conn, store)
    assert (out["looked"], out["sources"], out["blocked"], out["unknown"]) == (4, 4, 1, 1)
    assert out["left_out"] == {"SAME_PORTAL": 1, "SINGLE_POSTING": 1, "RESTRICTED_PLATFORM": 1}
    assert sorted(s["type"] for s in discover.registered(conn)) == ["greenhouse", "site", "site", "teamtailor"]
    again = source_import.run(conn, store)
    assert (again["sources"], again["merged"]) == (0, 4)
    # A source that delivers stays, and an empty field of a later file takes nothing away.
    conn.execute("update sources set health = 'OK', listed = 5 where catalog_id = %s", (a,))
    rows[0] = company(a, direct_job_listings_url="https://new.demo-a.example/list")
    store.put(source_import.FILE, json.dumps({"companies": rows}).encode(), "application/json")
    assert source_import.run(conn, store)["kept_working"] == 1
    assert len(discover.registered(conn)) == 4
    assert db.scalar(conn, "select careers_url from career_checks where catalog_id = %s", (a,)) == careers


def test_the_file_travels_sealed(settings):
    store = storage(settings)
    raw = json.dumps({"companies": [company("AKY-001")]}).encode()
    public = source_delivery.new_key(store)
    sealed = source_delivery.seal(public, raw)
    assert "AKY-001" not in sealed
    assert source_delivery.receive(store, sealed) == 1
    assert store.get(source_import.FILE) == raw
    with pytest.raises(FileNotFoundError):
        store.get(source_delivery.KEY)


def test_answers_travel_sealed_into_the_central_bank(conn, settings):
    store = storage(settings)
    rows = [
        {"key": "notice_period", "value": "invented notice"},
        {"key": "salary_expectation", "value": "invented TR", "scope": "country:TR"},
    ]
    sealed = source_delivery.seal(source_delivery.new_key(store), json.dumps(rows).encode())
    assert "invented" not in sealed
    out = source_delivery.receive_answers(conn, store, sealed)
    assert out == {"saved": ["notice_period@default", "salary_expectation@country:TR"]}
    assert db.scalar(conn, "select value from answer_bank where key = 'notice_period'") == "invented notice"
    assert db.scalar(conn, "select value from answer_bank_scopes where scope = 'country:TR'") == "invented TR"
    assert "invented" not in json.dumps(db.scalar(conn, "select operating_status()"))
    with pytest.raises(FileNotFoundError):
        store.get(source_delivery.KEY)
