import httpx

from aky_job_engine.pipelines import company_site as site

HOME = "<title>Örnek Yapı</title><p>Örnek Yapı inşaat</p><a href='/iletisim'>İletişim</a><a href='/kariyer'>Kariyer</a>"
PAGES = {
    "https://ornekyapi.com.tr/": HOME,
    "https://ornekyapi.com.tr/iletisim": "info@ornekyapi.com.tr",
    "https://ornekyapi.com.tr/kariyer": "Özgeçmiş: ik@ornekyapi.com.tr, ajans: ik@baska.example",
}


def web(pages, robots=""):
    def answer(r):
        if r.url.path == "/robots.txt":
            return httpx.Response(200, text=robots)
        page = pages.get(str(r.url))
        return httpx.Response(200, text=page, headers={"content-type": "text/html"}) if page else httpx.Response(404)

    return httpx.Client(transport=httpx.MockTransport(answer))


def test_only_addresses_published_on_the_companys_own_site_are_found():
    found = site.look("Örnek Yapı Sanayi A.Ş.", web(PAGES))
    assert (found.domain, found.desk, found.general) == (
        "ornekyapi.com.tr",
        ["ik@ornekyapi.com.tr"],
        ["info@ornekyapi.com.tr"],
    )
    assert found.pages["ik@ornekyapi.com.tr"].endswith("/kariyer")


def test_robots_and_missing_addresses_give_nothing():
    assert site.look("Örnek Yapı", web(PAGES, "User-agent: *\nDisallow: /kariyer")).desk == []
    assert site.look("Başka İnşaat", web(PAGES)).domain == ""


def test_a_namesake_is_not_taken_for_the_company():
    other = {"https://hillinsaat.com.tr/": "<title>Hill İnşaat</title>inşaat ik@hillinsaat.com.tr"}
    assert site.look("Hill International", web(other)).domain == ""


def test_a_job_named_in_the_query_is_kept_and_a_full_list_without_a_fitting_title_is_healthy():
    from aky_job_engine.collectors.site import _is_job_detail_url
    from aky_job_engine.models import Batch
    from aky_job_engine.pipelines.sources import _access_for_batch

    assert _is_job_detail_url("https://a.example/job-openings/detail?id=7")
    assert not _is_job_detail_url("https://a.example/job-openings/detail")
    assert _access_for_batch(Batch(listed=4, complete=True), "site") == ("OK", "")
    assert _access_for_batch(Batch(listed=4, complete=False), "site")[0] == "UNREAD"


def test_excluded_non_recruiting_addresses_are_filtered():
    html_page = (
        "Contact careers@acme.example or hr@acme.example. "
        "Do not send to noreply@acme.example, privacy@acme.example, kvkk@acme.example, "
        "accessibility@acme.example, support@acme.example, or press@acme.example."
    )
    found = site.addresses(html_page, "www.acme.example")
    assert found == {"careers@acme.example", "hr@acme.example"}


def test_outreach_tiers_and_honest_application_wording():
    from aky_job_engine.pipelines.outreach import outreach_tier, write

    assert outreach_tier(95) == "TARGETED_FULL"
    assert outreach_tier(90) == "TARGETED_FULL"
    assert outreach_tier(85) == "TARGETED_HR_ONLY"
    assert outreach_tier(80) == "TARGETED_HR_ONLY"
    assert outreach_tier(79) == "SITE_ONLY"

    base = {
        "title": "Project Controls Manager",
        "description": "EPC project controls, Primavera P6, cost control, earned value.",
        "external_id": "REQ-404",
        "company": "Acme EPC",
        "source_id": "site:acme",
        "role_family": "PROJECT_CONTROLS_PMO",
    }
    contact = {"person_name": "Jane Doe", "verification_status": "VERIFIED"}
    _, body_applied, _ = write(base | {"state": "APPLIED_CONFIRMED"}, contact)
    assert "submitted my application" in body_applied
    assert "(Ref: REQ-404)" in body_applied

    _, body_unapplied, _ = write(base | {"state": "DOCUMENTS_READY"}, contact)
    assert "submitted my application" not in body_unapplied
    assert "writing regarding" in body_unapplied
    assert "(Ref: REQ-404)" in body_unapplied
