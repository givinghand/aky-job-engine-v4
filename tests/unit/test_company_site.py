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
