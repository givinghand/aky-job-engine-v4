"""Unit tests for Section 6 source quality/classification & Section 8.A DRY_RUN email preview."""

from __future__ import annotations

import hashlib
import json

import httpx
import pytest

from aky_job_engine.collectors import site
from aky_job_engine.models import Batch, Posting
from aky_job_engine.pipelines import sources, submit

TEXT = "Project Controls Manager for EPCM infrastructure and industrial automation projects in Istanbul. " * 12
BASE = "https://careers.fichtner-demo.example"


def _client(pages: dict[str, str | int]) -> httpx.Client:
    def answer(request: httpx.Request) -> httpx.Response:
        body = pages.get(str(request.url).split("?")[0])
        if body is None:
            return httpx.Response(404)
        if isinstance(body, int):
            return httpx.Response(body)
        return httpx.Response(200, text=body)

    return httpx.Client(transport=httpx.MockTransport(answer), follow_redirects=True)


def _job_html(title: str = "Senior Project Controls Manager") -> str:
    node = {
        "@context": "https://schema.org",
        "@type": "JobPosting",
        "title": title,
        "description": f"<p>{TEXT}</p>",
        "jobLocation": {"address": {"addressLocality": "Istanbul", "addressCountry": {"name": "TR"}}},
    }
    return f'<html><script type="application/ld+json">{json.dumps(node)}</script></html>'


def test_site_reader_falls_back_to_start_page_when_sitemap_only_has_template_links():
    """Reproduces the Fichtner / Lödige bug: sitemap only lists bare template links while real jobs are on start."""
    detail_url = f"{BASE}/job-openings/detail/senior-project-controls-manager/"
    sitemap = (
        '<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        f"<url><loc>{BASE}/job-openings/detail/</loc></url>"
        f"<url><loc>{BASE}/job-openings/unsolicited-application/</loc></url>"
        "</urlset>"
    )
    start_html = f'<html><a href="{detail_url}">Senior Project Controls Manager</a></html>'
    pages = {
        f"{BASE}/sitemap.xml": sitemap,
        f"{BASE}/job-openings/": start_html,
        detail_url: _job_html(),
    }
    batch = site.run({"id": "site:TEST", "token": f"{BASE}/job-openings/", "company": "Fichtner Demo"}, _client(pages))
    assert len(batch.postings) == 1
    assert batch.postings[0].title == "Senior Project Controls Manager"
    assert batch.error == ""


def test_site_reader_prioritizes_career_and_en_sitemaps_in_sitemapindex():
    """Reproduces multilingual sitemap truncation (Lödige): career/en sitemaps must come before cn/blog."""
    detail_url = f"{BASE}/en-global/career/careerdetail/project-controls-lead/"
    children = (
        "".join(f"<sitemap><loc>{BASE}/cn-cn/blog-sitemap-{i}.xml</loc></sitemap>" for i in range(15))
        + f"<sitemap><loc>{BASE}/en-global/career-sitemap.xml</loc></sitemap>"
    )
    idx = f'<?xml version="1.0"?><sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{children}</sitemapindex>'
    career_map = (
        '<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        f"<url><loc>{detail_url}</loc></url></urlset>"
    )
    pages = {
        f"{BASE}/sitemap.xml": idx,
        f"{BASE}/en-global/career-sitemap.xml": career_map,
        detail_url: _job_html("Project Controls Lead"),
    }
    batch = site.run({"id": "site:LODIGE", "token": f"{BASE}/en-global/careers/", "company": "Lodige"}, _client(pages))
    assert len(batch.postings) == 1
    assert batch.postings[0].title == "Project Controls Lead"


@pytest.mark.parametrize(
    ("access", "code", "batch", "expected"),
    [
        ("OK", "", Batch(postings=[Posting("s", "1", "C", "T", "https://a.example", "https://a.example")]), "OK"),
        ("NO_JOBS", "", Batch(postings=[], listed=0, complete=True), "EMPTY_LIST"),
        ("UNREAD", "LISTED_DETAILS_UNREAD", Batch(postings=[], listed=12, opened=0), "LISTED_DETAILS_UNREAD"),
        ("UNREAD", "NO_JOBPOSTING_DATA", Batch(postings=[], listed=3, opened=3, unparsed=3), "PARSE_ERROR"),
        ("ERROR", "NETWORK_ERROR", None, "NETWORK_ERROR"),
        ("POLICY_BLOCKED", "HTTP_403", None, "ACCESS_RESTRICTED"),
        ("POLICY_BLOCKED", "ROBOTS_TXT", None, "ACCESS_RESTRICTED"),
        ("ERROR", "HTTP_404", None, "INVALID_SOURCE_URL"),
        ("MISSING", "NO_OFFICIAL_ENTRY", None, "INVALID_SOURCE_URL"),
        ("ERROR", "HTTP_503", None, "TRANSIENT_OUTAGE"),
    ],
)
def test_seven_way_source_classification_never_hides_unreadable_as_empty(access, code, batch, expected):
    assert sources.classify_source_outcome(access, code, batch) == expected


def test_unreadable_site_with_listed_urls_is_not_classified_as_healthy_ok():
    """SSI Schäfer / Lödige with non-matching or unreadable listed links must never be OK or NO_JOBS."""
    pages = {
        "https://demo-unreadable.example/careers": (
            '<html><a href="https://demo-unreadable.example/careers/about-working-at-demo-123">About</a></html>'
        ),
    }
    found = sources.examine("AKY-999", "Demo Unreadable", "https://demo-unreadable.example/careers", _client(pages))
    assert found.access == "UNREAD"
    assert sources.classify_source_outcome(found.access, found.code, found.batch) == "LISTED_DETAILS_UNREAD"


def test_official_email_application_dry_run_preview_sends_nothing():
    class FakeStore:
        def __init__(self) -> None:
            self.files = {
                "jobs/10/v1/cv.pdf": b"%PDF-1.4 synthetic cv %%EOF",
                "jobs/10/v1/cover.pdf": b"%PDF-1.4 synthetic cover %%EOF",
            }

        def get(self, key: str) -> bytes:
            return self.files[key]

    class ExplodingMail:
        def send(self, *_a, **_kw) -> str:
            raise AssertionError("DRY_RUN preview must never call mail.send()")

    app = {
        "id": 10,
        "company": "Woodgrove Engineering",
        "title": "Project Controls Manager",
        "role_family": "PROJECT_CONTROLS_PMO",
        "description": "Apply to careers@woodgrove.example with your CV. " + TEXT,
    }
    portal = submit.EmailPortal(
        app,
        "careers@woodgrove.example",
        "submit:dry:10:initial",
        ExplodingMail(),  # type: ignore[arg-type]
        FakeStore(),  # type: ignore[arg-type]
    )
    preview = portal.preview(10, {"cv_pdf": "jobs/10/v1/cv.pdf", "cover_letter_pdf": "jobs/10/v1/cover.pdf"})
    assert preview["mode"] == "DRY_RUN_PREVIEW"
    assert preview["real_email_sent"] is False
    assert preview["recipient_domain"] == "woodgrove.example"
    assert "careers@woodgrove.example" not in preview["recipient_masked"]
    assert preview["company"] == "Woodgrove Engineering"
    by_kind = {a["kind"]: a for a in preview["attachments"]}
    assert by_kind["cv_pdf"]["sha256"] == hashlib.sha256(b"%PDF-1.4 synthetic cv %%EOF").hexdigest()
    assert by_kind["cover_letter_pdf"]["sha256"] == hashlib.sha256(b"%PDF-1.4 synthetic cover %%EOF").hexdigest()
