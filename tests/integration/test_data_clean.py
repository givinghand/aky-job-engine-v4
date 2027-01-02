"""Facts for the filters, the clean-up of test and simulated records, and certain duplicates."""

from datetime import UTC, datetime

import demo

from aky_job_engine import database as db
from aky_job_engine.adapters.storage import storage
from aky_job_engine.pipelines import classify, datacheck, facts, submit, tailor


def test_facts_read_what_is_there_and_guess_nothing():
    assert facts.work_area("Senior Project Controls Manager", "")[0] == "PROJECT_CONTROLS"
    assert facts.work_area("Planlama Mühendisi", "")[0] == "PLANNING"
    assert facts.work_area("İhale ve Teklif Uzmanı", "")[0] == "TENDER"
    assert facts.work_area("Receptionist", "welcomes guests")[0] == "OTHER"
    assert facts.place("Istanbul, Türkiye") == ("TR", "İstanbul")
    assert facts.place("Doha, Qatar") == ("QA", "Doha")
    assert facts.place("Austin, TX") == ("US", None)
    assert facts.place("Remote") == (None, None)
    assert facts.work_model(None, "London", "Planner", "We offer a hybrid working model.") == "HYBRID"
    assert facts.work_model("onsite", "London", "Planner", "hybrid working") == "ONSITE"
    assert facts.work_model(None, "London", "Engineer", "hybrid cloud at remote sites") is None
    assert facts.place("Reno, Nevada") == ("US", None)
    assert facts.level("Project Planner") == "SPECIALIST"
    assert facts.level("Planlama Şefi") == "LEAD_CHIEF"
    assert facts.employment("Cost Engineer", None, "This is a full-time, permanent position.") == "FULL_TIME"
    assert facts.employment("Contracts Manager", None, "manages contracts") is None
    seen = datetime(2027, 1, 2, tzinfo=UTC)
    at, precision = facts.published("Posted 4 months ago", seen)
    assert precision == "APPROXIMATE" and 110 < (seen - at).days < 130
    assert facts.published("2026-11-03T10:00:00Z", seen) == (datetime(2026, 11, 3, tzinfo=UTC), "DAY")
    assert facts.published("recently", seen) == (None, "UNKNOWN")


def test_clean_up_removes_tests_and_simulation_and_keeps_real_postings(conn, settings, monkeypatch):
    from cryptography.fernet import Fernet

    monkeypatch.setenv("BACKUP_ENCRYPTION_KEY", Fernet.generate_key().decode())
    demo.collect(conn)
    classify.run(conn)
    tailor.run(conn, settings)
    submit.hand_out(conn, settings)
    conn.commit()
    conn.execute(
        "update job_postings set url = replace(url, 'example.', 'employer-')"
    )  # the demo's postings stand for real ones
    one = conn.execute("select * from job_postings where status = 'SHORTLISTED' order by id limit 1").fetchone()
    columns = "company_id, source_id, title, description, description_hash, location, status"
    conn.execute(
        f"insert into job_postings ({columns}, canonical_hash, url, apply_url) select {columns}, 'x', 'https://example.com/jobs/x', 'https://example.com/jobs/x' from job_postings where id = %s",
        (one["id"],),
    )
    conn.execute(
        f"insert into job_postings ({columns}, canonical_hash, url, apply_url) select {columns}, 'z', url || '?utm_source=a', apply_url from job_postings where id = %s",
        (one["id"],),
    )
    conn.commit()
    real = db.scalar(conn, "select count(*) from job_postings where url not like '%%example.com%%'")
    simulated = db.scalar(conn, "select count(*) from applications where dry_run")
    assert simulated > 0

    store = storage(settings)
    got = datacheck.clean(conn, store)
    assert got["removed"]["test_postings"] == 1 and got["removed"]["simulated_applications"] == simulated
    assert got["merged"]["certain"] == 1
    assert db.scalar(conn, "select count(*) from job_postings") == real
    assert db.scalar(conn, "select count(*) from applications where dry_run") == 0
    assert got["after"]["simulation"]["test_postings"] == 0
    rows = [r["x"] for r in conn.execute("select x from job_facts() as t(x)").fetchall()]
    assert len(rows) == db.scalar(conn, "select count(*) from job_postings where duplicate_of is null")
    assert all(r["work_area"] and r["seniority"] for r in rows)

    # from now on a test posting does not get in
    conn.execute(
        f"insert into job_postings ({columns}, canonical_hash, url, apply_url) select {columns}, 'y', 'https://example.com/jobs/y', 'https://example.com/jobs/y' from job_postings where id = %s",
        (one["id"],),
    )
    assert db.scalar(conn, "select count(*) from job_postings") == real
    conn.commit()
    assert datacheck.keep_clean(conn, store) == {}


def test_a_link_is_gone_only_on_404_and_a_platform_is_never_asked(conn, settings):
    import httpx

    demo.collect(conn)
    classify.run(conn)
    ids = [
        r["id"] for r in conn.execute("select id from job_postings where status = 'SHORTLISTED' order by id limit 4")
    ]
    urls = [
        "https://a.employer.io/gone",
        "https://b.employer.io/wall",
        "https://www.linkedin.com/jobs/view/1",
        "https://c.employer.io/ok",
    ]
    for i, url in zip(ids, urls, strict=True):
        conn.execute("update job_postings set url = %s where id = %s", (url, i))
    conn.execute("update job_postings set last_seen = now() - interval '9 days' where id = %s", (ids[0],))
    conn.commit()
    asked = []

    def answer(request):
        asked.append(request.url.host)
        return httpx.Response({"/gone": 404, "/wall": 403}.get(request.url.path, 200))

    got = datacheck.check_links(conn, httpx.Client(transport=httpx.MockTransport(answer)), pause=0)
    rows = {
        r["id"]: r for r in conn.execute("select id, status, link_status from job_postings where id = any(%s)", (ids,))
    }
    assert [rows[i]["link_status"] for i in ids] == ["GONE", "UNKNOWN", "UNKNOWN", "OK"]
    assert rows[ids[0]]["status"] == "CLOSED" and rows[ids[1]]["status"] == "SHORTLISTED"
    assert "www.linkedin.com" not in asked and got["results"]["closed"] == 1
    assert datacheck.report(conn, storage(settings))["consistency_open"]["checked"] > 0


def test_the_sample_is_readable_only_with_the_private_key(conn):
    import base64
    import gzip
    import json

    from cryptography.fernet import Fernet
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding, rsa

    demo.collect(conn)
    classify.run(conn)
    conn.execute("update job_postings set description = repeat('planning ', 60) where status = 'SHORTLISTED'")
    conn.commit()
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    public = key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    sealed = datacheck.sealed_sample(conn, base64.b64encode(public).decode(), 3)
    assert "planning" not in sealed and "Manager" not in sealed
    head, body = sealed.split(".", 1)
    secret = key.decrypt(
        base64.b64decode(head), padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None)
    )
    rows = json.loads(gzip.decompress(Fernet(secret).decrypt(body.encode())))
    assert len(rows) == 3 and rows[0]["title"] and rows[0]["description"].startswith("planning")


def test_facts_read_the_cases_the_sample_check_found_wrong():
    assert facts.work_area("Subcontracting Buyer", "Supporto agli approvvigionamenti")[0] == "PROCUREMENT"
    assert facts.work_area("Project Manager (Consultancy)", "consultancy consulting advice")[0] == "PROJECT_MANAGEMENT"
    assert facts.work_area("Project Engineer", "planning and more planning")[0] == "PROJECT_MANAGEMENT"
    assert facts.work_area("Senior Project Engineer BMS/SCADA", "design management, design manager")[0] == (
        "ENGINEERING_MANAGEMENT"
    )
    assert facts.level("Tender Co-Ordinator") == "SPECIALIST"
    assert facts.level("Stagiaire PMO") == "ENGINEER"
    assert facts.employment("Stagiaire PMO", None, "") == "INTERNSHIP"
    assert facts.employment("Project Manager", None, "open to discussing part time and hybrid") is None
    assert facts.employment("Planner", None, "This is a part time position") == "PART_TIME"
    assert facts.place("London", "Commercial Cost Manager - Norway") == ("NO", None)
    assert facts.work_model(None, "Glasgow", "Planner", "Work Pattern: Hybrid") == "HYBRID"
    assert facts.work_model(None, "Crawley", "Engineer", "Telework Type: Full-Time Office/Project") == "ONSITE"
    assert "INFRASTRUCTURE" not in facts.industries("X", "Paralegal", "AI infrastructure. AI infrastructure.")
    assert classify.prefilter("Stagiaire PMO") == classify.prefilter("Paralegal, Procurement") == "UNRELATED_FUNCTION"
