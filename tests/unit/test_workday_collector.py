"""Unit tests for the read-only Workday CXS discovery collector."""

from __future__ import annotations

import httpx
import pytest

from aky_job_engine.collectors import COLLECTORS, workday
from aky_job_engine.net import SourceError


def test_workday_is_registered_and_parses_urls():
    assert "workday" in COLLECTORS
    assert workday.parse_board("https://acme.wd3.myworkdayjobs.com/en-US/External_Careers") == (
        "acme.wd3.myworkdayjobs.com",
        "acme",
        "External_Careers",
    )
    assert workday.parse_board("https://example.com/careers") is None


def test_workday_collects_postings_and_full_descriptions():
    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "POST" and req.url.path == "/wday/cxs/acme/Careers/jobs":
            return httpx.Response(
                200,
                json={
                    "total": 1,
                    "jobPostings": [
                        {
                            "title": "Project Controls Manager",
                            "externalPath": "/job/Istanbul/Project-Controls-Manager_R-101",
                            "locationsText": "Istanbul, Turkey",
                            "bulletFields": ["R-101"],
                        }
                    ],
                },
            )
        if req.method == "GET" and req.url.path.endswith("/Project-Controls-Manager_R-101"):
            return httpx.Response(
                200,
                json={
                    "jobPostingInfo": {
                        "jobDescription": "<p>EPC Project Controls, Primavera P6, cost engineering.</p>",
                        "startDate": "2027-01-01",
                        "location": "Istanbul, Turkey",
                    }
                },
            )
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    batch = workday.run(
        {"url": "https://acme.wd3.myworkdayjobs.com/en-US/Careers", "company": "Acme EPC"},
        client=client,
    )
    assert batch.listed == 1
    assert len(batch.postings) == 1
    p = batch.postings[0]
    assert p.external_id == "R-101"
    assert p.title == "Project Controls Manager"
    assert p.company == "Acme EPC"
    assert "Primavera P6" in p.description
    assert p.url == "https://acme.wd3.myworkdayjobs.com/Careers/job/Istanbul/Project-Controls-Manager_R-101"


def test_workday_rejects_bad_url_and_http_error():
    with pytest.raises(SourceError, match="WORKDAY_BAD_URL"):
        workday.run({"url": "https://example.com/jobs"})

    client = httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(503)))
    with pytest.raises(SourceError, match="HTTP_503"):
        workday.run({"url": "https://acme.wd3.myworkdayjobs.com/en-US/Careers"}, client=client)
