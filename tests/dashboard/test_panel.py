"""The built panel in a real browser, against the invented project."""

import hashlib
import json
import re

import pytest
from conftest import EMAIL, EVIL, PASSWORD, STUB_PDF

PAGES = ["", "ozet", "basvuru", "ilanlar", "mudahale", "sirketler", "motorlar", "cv"]
PHONE, DESKTOP = {"width": 390, "height": 844}, {"width": 1280, "height": 900}


@pytest.fixture
def tab(browser):
    """Gives a function that opens a page in a fresh browser profile. Anything on the console fails the test at the end."""
    opened, trouble = [], []

    def start(**how):
        context = browser.new_context(**({"viewport": DESKTOP, "locale": "tr-TR"} | how))
        page = context.new_page()
        page.trouble = trouble
        page.on("pageerror", lambda e: trouble.append(str(e)))
        page.on("console", lambda m: m.type == "error" and trouble.append(m.text))
        opened.append(context)
        return page

    yield start
    for c in opened:
        c.close()
    assert [t for t in trouble if "Failed to load resource" not in t and "ERR_" not in t] == []


def sign_in(page, url, password=PASSWORD, keep=False):
    page.goto(url)
    page.get_by_label("E-posta").fill(EMAIL)
    page.get_by_label("Şifre").fill(password)
    if keep:
        page.get_by_label("Bu cihazda oturumu açık tut").check()
    page.get_by_role("button", name="Giriş yap").click()


def ready(page):
    page.wait_for_selector("nav.menu ~ main > :is(.card, .mode, .motors)")


def stored(page):
    return page.evaluate("[Object.keys(sessionStorage), Object.keys(localStorage).filter(k => k !== 'aky-panel-theme'), document.cookie]")  # fmt: skip


def test_sign_in_and_out(project, panel, tab):
    url, page = panel(project), tab()
    sign_in(page, url, "wrong password")
    page.get_by_text("E-posta veya şifre yanlış.").wait_for()
    assert stored(page) == [[], [], ""]
    sign_in(page, url)
    ready(page)
    assert stored(page) == [["aky-panel-session"], [], ""]
    page.get_by_role("button", name="Oturumu kapat").click()
    page.get_by_role("button", name="Giriş yap").wait_for()
    assert stored(page) == [[], [], ""] and "puan" not in page.inner_text("body").lower()
    page.reload()
    page.get_by_role("button", name="Giriş yap").wait_for()
    with project.admin() as c:
        assert c.execute("select count(*) as n from auth.sessions").fetchone()["n"] == 0


def test_nothing_of_the_data_is_kept_on_the_device(project, panel, tab):
    url, page = panel(project), tab()
    sign_in(page, url, keep=True)
    for name in PAGES:
        page.goto(f"{url}#/{name}")
        ready(page)
    session, local, cookies = stored(page)
    assert (session, local, cookies) == ([], ["aky-panel-session"], "")
    held = page.evaluate("Object.values(localStorage).join() + location.href")
    assert "Demo" not in held and EMAIL not in held
    page.wait_for_function("navigator.serviceWorker.controller")
    kept = page.evaluate("""async () => { const out = []; for (const n of await caches.keys()) { const c = await caches.open(n);
        for (const r of await c.keys()) out.push([r.url, await (await c.match(r)).text()]); } return out; }""")
    assert kept and all(u.startswith(url) and "Demo Data Centres" not in text for u, text in kept)
    assert page.evaluate("indexedDB.databases().then(d => d.length)") == 0


def test_first_password_through_the_mailed_link(project, panel, tab):
    url, page = panel(project), tab()
    code = project.code()
    page.goto(f"{url}#davet={code}")
    page.get_by_role("heading", name="Şifreni belirle").wait_for()
    assert code not in page.evaluate("location.href")

    def save(a, b):
        page.get_by_label("Yeni şifre", exact=True).fill(a)
        page.get_by_label("Yeni şifre, tekrar").fill(b)
        page.get_by_role("button", name="Şifreyi kaydet").click()

    save("one long password", "another password")
    page.get_by_text("İki şifre aynı değil.").wait_for()
    save("twelve chars", "twelve chars")
    page.get_by_text("Şifre yeterince güçlü değil").wait_for()
    save("a much longer password", "a much longer password")
    ready(page)
    assert project.passwords[EMAIL] == "a much longer password"
    again = tab()
    again.goto(f"{url}#davet={code}")
    again.get_by_label("Yeni şifre", exact=True).fill("a much longer password")
    again.get_by_label("Yeni şifre, tekrar").fill("a much longer password")
    again.get_by_role("button", name="Şifreyi kaydet").click()
    again.get_by_text("Bu bağlantı kullanılmış veya süresi dolmuş").wait_for()


@pytest.mark.parametrize("size", [PHONE, DESKTOP], ids=["phone", "desktop"])
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_every_page_fits_the_screen(project, panel, tab, size, theme):
    url, page = panel(project), tab(viewport=size, color_scheme=theme)
    sign_in(page, url)
    ready(page)
    for name in [*PAGES, "ilan/1", "sirket/EX-001"]:
        page.goto(f"{url}#/{name}")
        ready(page)
        wide, view = page.evaluate("[document.documentElement.scrollWidth, innerWidth]")
        assert wide <= view, name
        assert page.locator("main").inner_text().strip()
    dark = page.evaluate("getComputedStyle(document.body).backgroundColor")
    assert (sum(map(int, re.findall(r"\d+", dark)[:3])) < 200) == (theme == "dark")
    assert page.trouble == []


def test_only_real_figures_are_shown(project, panel, tab):
    url, page = panel(project), tab()
    sign_in(page, url)
    page.goto(f"{url}#/ozet")
    ready(page)
    row = page.locator("tr", has_text="Doğrulanmış başvuru")
    seen = project.view("overview", project.claims())["worlds"]
    assert [c.strip() for c in row.locator("td").all_inner_texts()] == [str(seen["REAL"]["confirmed"])] == ["1"]
    assert page.get_by_text("Gerçek gönderim kapalı").count() == 1
    assert "Simülasyon" not in page.inner_text("body")


def test_foreign_text_stays_text(project, panel, tab):
    url, page = panel(project), tab()
    sign_in(page, url)
    page.goto(f"{url}#/mudahale")
    ready(page)
    with project.admin() as c:
        job = c.execute("select id from aky.job_postings where title = %s", (EVIL,)).fetchone()["id"]
    page.goto(f"{url}#/ilan/{job}")
    page.get_by_role("heading", name=EVIL).wait_for()
    assert page.title() != "HACKED" and page.locator("main img").count() == 0
    assert page.locator("a[href^='javascript']").count() == 0
    blocked = page.evaluate(
        """() => { try { document.body.innerHTML = '<b>x</b>'; return 'written'; } catch (e) { return e.name; } }"""
    )
    assert blocked == "TypeError"
    page.trouble.clear()  # the browser reports that blocked attempt


def test_a_link_asks_for_a_view_and_a_search(project, panel, tab):
    url, page = panel(project), tab()
    sign_in(page, url)
    page.goto(f"{url}#/basvuru?q=demo+epc")
    page.locator("table.jobs tbody tr", has_text="Demo EPC").first.wait_for()
    assert page.locator("table.jobs tbody tr", has_text="Demo Consulting").count() == 0


def test_a_file_is_saved_only_after_it_is_proven_to_be_the_postings_own(project, panel, tab):
    url, page = panel(project), tab()
    sign_in(page, url)
    with project.admin() as c:
        c.execute("update aky.cv_files set sha256 = %s", (hashlib.sha256(STUB_PDF).hexdigest(),))
    page.goto(f"{url}#/cv")
    card = page.locator("article", has=page.locator(".files button")).first
    with page.expect_download() as got:
        card.locator(".files button").first.click()
    assert got.value.suggested_filename.endswith(".pdf")
    assert project.signed and {seconds for _, seconds in project.signed} == {120}
    with project.admin() as c:
        c.execute("update aky.cv_files set sha256 = %s", ("0" * 64,))
    page.reload()
    page.locator(".files button").first.click()
    page.get_by_text("Bu belge doğrulanamadı (FINGERPRINT_MISMATCH)").wait_for()


def test_lost_connection_keeps_what_is_shown(project, panel, tab):
    url, page = panel(project), tab()
    sign_in(page, url)
    ready(page)
    project.down = True
    page.get_by_role("button", name="Yenile").click()
    page.get_by_text("Sunucuya ulaşılamadı").wait_for()
    assert (
        "tarihli" in page.get_by_role("alert").inner_text()
        and page.get_by_role("button", name="Başvurulacaklar").count()
    )
    page.goto(f"{url}#/motorlar")
    page.get_by_text("Sunucuya ulaşılamadı").wait_for()
    project.down = False
    page.get_by_role("button", name="Yeniden dene").click()
    page.wait_for_selector("main > .motors")
    assert page.get_by_text("Sunucuya ulaşılamadı").count() == 0


def test_empty_database(empty_project, panel, tab):
    url, page = panel(empty_project), tab(viewport=PHONE)
    sign_in(page, url)
    ready(page)
    for name in PAGES:
        page.goto(f"{url}#/{name}")
        ready(page)
        text = page.locator("main").inner_text()
        assert not re.search(r"undefined|null|NaN|Invalid", text), name


def test_session_ends_when_access_is_taken_away(project, panel, tab):
    url, page = panel(project), tab()
    sign_in(page, url)
    ready(page)
    with project.admin() as c:
        c.execute("update aky.dashboard_users set revoked_at = now()")
    page.get_by_role("button", name="Yenile").click()
    page.get_by_text("Bu oturum panele erişemiyor").wait_for()
    assert stored(page) == [[], [], ""] and page.get_by_text("Demo").count() == 0


def test_an_idle_session_ends_and_an_expired_token_is_renewed(project, panel, tab):
    url, page = panel(project), tab()
    page.clock.install()
    project.ttl = 5  # every answer comes with a token that is about to end
    sign_in(page, url)
    ready(page)
    first = json.loads(page.evaluate("sessionStorage.getItem('aky-panel-session')"))["access_token"]
    page.get_by_role("button", name="Yenile").click()
    page.wait_for_function(
        "old => JSON.parse(sessionStorage.getItem('aky-panel-session')).access_token !== old", arg=first
    )
    page.clock.run_for(31 * 60_000)
    page.get_by_text("30 dakika işlem yapılmadığı için").wait_for()
    assert stored(page) == [[], [], ""]


def test_the_panel_says_that_it_starts_nothing(project, panel, tab):
    url, page = panel(project), tab()
    sign_in(page, url)
    page.goto(f"{url}#/motorlar")
    page.get_by_text("Bu panel Antigravity'yi başlatmaz.").wait_for()
    assert page.locator(".motors > *").count() == 10
    assert page.locator("a[href='https://github.com/example/engine/actions/workflows/manual-resume.yml']").count()
