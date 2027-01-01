"""Readers for company careers sites, and the way from a careers page to a source."""

import json

import httpx
import pytest

from aky_job_engine.collectors import personio, recruitee, site, teamtailor, web, workable
from aky_job_engine.collectors.inbox_alerts import job_ref
from aky_job_engine.net import SourceError
from aky_job_engine.pipelines import channels, sources

SRC = {"id": "x:AKY-000", "token": "demo", "company": "Demo"}
TEXT = "Project controls, cost and budget. " * 30


def client(pages):
    def answer(request):
        body = pages.get(str(request.url).split("?")[0])
        if body is None:
            return httpx.Response(404)
        if isinstance(body, int):
            return httpx.Response(body)
        return httpx.Response(200, text=body if isinstance(body, str) else json.dumps(body))

    return httpx.Client(transport=httpx.MockTransport(answer), follow_redirects=True)


def job(title="Project Controls Manager", **more):
    node = {"@context": "https://schema.org", "@type": "JobPosting", "title": title, "description": f"<p>{TEXT}</p>"}
    node["jobLocation"] = {"address": {"addressLocality": "Istanbul", "addressCountry": {"name": "TR"}}}
    return f'<html><script type="application/ld+json">{json.dumps(node | more)}</script></html>'


def urlset(*urls):
    rows = "".join(f"<url><loc>{u}</loc></url>" for u in urls)
    return f'<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{rows}</urlset>'


BASE = "https://jobs.demo.example"
OPEN = f"{BASE}/job/Istanbul-Project-Controls-Manager/1/"
NURSE = f"{BASE}/job/Berlin-Night-Nurse/2/"


def test_a_careers_site_is_read_through_its_sitemap_and_only_fitting_titles_are_opened():
    pages = {f"{BASE}/robots.txt": f"Sitemap: {BASE}/map.xml", f"{BASE}/map.xml": urlset(OPEN, NURSE), OPEN: job()}
    batch = site.run(SRC | {"token": f"{BASE}/search"}, client(pages))
    (p,) = batch.postings
    assert (p.title, p.location, p.url) == ("Project Controls Manager", "Istanbul, TR", OPEN)
    assert (batch.listed, batch.opened, batch.unparsed, batch.complete) == (2, 1, 0, True)
    again = site.run(SRC | {"token": f"{BASE}/search", "known": {p.external_id}}, client(pages))
    assert again.present == [p.external_id] and not again.postings and again.opened == 0


def test_an_expired_posting_is_left_out():
    pages = {f"{BASE}/sitemap.xml": urlset(OPEN), OPEN: job(validThrough="2020-01-01")}
    assert site.run(SRC | {"token": f"{BASE}/x"}, client(pages)).postings == []


def test_microdata_with_nested_elements_is_read():
    page = """<div itemscope itemtype="http://schema.org/JobPosting"><h1><span itemprop="title">Cost Engineer</span></h1>
      <meta itemprop="datePosted" content="2026-12-01"><span class="jobdescription"><div><span>Cost</span>
      <span>control</span></div><div>and budget</div></span></div>"""
    node = site.job_posting(page)
    assert node["title"] == "Cost Engineer" and "Cost" in node["description"] and "budget" in node["description"]


def test_a_page_without_posting_data_is_counted_not_invented():
    pages = {f"{BASE}/sitemap.xml": urlset(OPEN), OPEN: "<html><h1>Project Controls Manager</h1></html>"}
    batch = site.run(SRC | {"token": f"{BASE}/x"}, client(pages))
    assert (batch.postings, batch.unparsed, batch.error) == ([], 1, "NO_JOBPOSTING_DATA")


@pytest.mark.parametrize(
    "pages,code",
    [
        ({f"{BASE}/robots.txt": "User-agent: *\nDisallow: /"}, "ROBOTS_TXT"),
        ({f"{BASE}/sitemap.xml": 429, f"{BASE}/x": 429}, "HTTP_429"),
        ({f"{BASE}/x": "<html></html>"}, "NO_JOB_PAGES_LISTED"),
    ],
)
def test_a_refusal_is_reported_and_not_worked_around(pages, code):
    with pytest.raises(SourceError, match=code):
        site.run(SRC | {"token": f"{BASE}/x"}, client(pages))


@pytest.mark.parametrize(
    "url",
    ["http://a.example/x", "https://127.0.0.1/x", "https://localhost/x", "https://www.linkedin.com/jobs"],
)
def test_addresses_that_are_never_asked(url):
    assert not web.public(url)


def test_documented_lists():
    offers = {"offers": [{"id": 1, "title": "Cost Engineer", "careers_url": "https://demo.recruitee.com/o/1",
                          "city": "Istanbul", "country": "Turkey", "description": TEXT}]}  # fmt: skip
    (p,) = recruitee.run(SRC, client({"https://demo.recruitee.com/api/offers/": offers})).postings
    assert p.location == "Istanbul, Turkey"
    xml = """<workzag-jobs><position><id>7</id><name>Cost Engineer</name><office>Istanbul</office>
      <jobDescriptions><jobDescription><name>Task</name><value>Budget</value></jobDescription></jobDescriptions></position></workzag-jobs>"""
    (p,) = personio.run(SRC, client({"https://demo.jobs.personio.de/xml": xml})).postings
    assert p.url == "https://demo.jobs.personio.de/job/7" and "Budget" in p.description
    body = {
        "jobs": [{"shortcode": "A1", "title": "Planner", "url": "https://apply.workable.com/j/A1", "city": "Istanbul"}]
    }
    assert (
        workable.run(SRC, client({"https://apply.workable.com/api/v1/widget/accounts/demo": body}))
        .postings[0]
        .external_id
        == "A1"
    )
    rss = """<rss xmlns:tt="t"><channel><item><title>Planner</title><link>https://jobs.demo.example/jobs/1</link>
      <guid>g1</guid><tt:locations><tt:location><tt:city>Istanbul</tt:city></tt:location></tt:locations></item></channel></rss>"""
    (p,) = teamtailor.run(SRC | {"token": "jobs.demo.example"}, client({f"{BASE}/jobs.rss": rss})).postings
    assert (p.external_id, p.location) == ("g1", "Istanbul")


def test_one_company_from_careers_page_to_postings():
    pages = {
        "https://demo.example/careers": f'<a href="{BASE}/search">Open positions</a>',
        f"{BASE}/search": "<html>Search jobs</html>",
        f"{BASE}/sitemap.xml": urlset(OPEN),
        OPEN: job(),
    }
    found = sources.examine("AKY-000", "Demo — Nowhere / Demo", "https://demo.example/careers", client(pages))
    assert (found.company, found.access, found.kind) == ("Demo", "OK", "site")
    assert [p.title for p in found.batch.postings] == ["Project Controls Manager"]
    refused = sources.examine("AKY-001", "Shut", "https://shut.example/", client({"https://shut.example/": 403}))
    assert (refused.access, refused.code, refused.batch) == ("POLICY_BLOCKED", "HTTP_403", None)


def test_other_platform_links_in_alerts():
    assert job_ref("https://tr.indeed.com/rc/clk?x=1&jk=0123456789abcdef")[:2] == ("alert:indeed", "0123456789abcdef")
    assert job_ref("https://www.glassdoor.com/partner/jobListing.htm?pos=1&jobListingId=1009999999")[:2] == (
        "alert:glassdoor",
        "1009999999",
    )
    assert job_ref("https://indeed.com.evil.example/viewjob?jk=0123456789abcdef") is None


def test_a_portal_that_wants_an_account_is_manual():
    app = {"description": "x", "refused": False, "provider": "site"}
    url = "https://a.wd1.myworkdayjobs.com/x/job/1"
    assert channels.classify(app | {"apply_url": url}) == ("MANUAL", "ACCOUNT_REQUIRED")


def test_the_place_is_taken_from_the_page_when_structured_data_leaves_it_out():
    page = job(jobLocation=None) + '<span class="jobGeoLocation">Milano, IT</span>'
    assert site.place_of(site.job_posting(page), page, OPEN) == "Milano, IT"
    bare = job(jobLocation=None)
    assert site.place_of(site.job_posting(bare), bare, OPEN) == "Istanbul"
    assert site.place_of(site.job_posting(bare), bare, f"{BASE}/job/Project-Manager/3/") == ""


def test_a_posting_stored_without_a_place_is_read_again_and_not_closed():
    pages = {f"{BASE}/sitemap.xml": urlset(OPEN), OPEN: job()}
    ident = site.ident(OPEN)
    batch = site.run(SRC | {"token": f"{BASE}/x", "known": {ident}, "reread": {ident}}, client(pages))
    assert [p.external_id for p in batch.postings] == [ident] and batch.present == []
