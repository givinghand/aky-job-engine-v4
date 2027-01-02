"""The extension's side panel in a real browser, against the real database functions and the real document files.

Only Chrome's own API is a stand-in. Nothing is sent to any employer and no real site is opened.
"""

from __future__ import annotations

import functools
import hashlib
import http.server
import json
import re
from pathlib import Path

import demo
import psycopg
import pytest
from conftest import EMAIL, KEY, PASSWORD, handler, serve

from aky_job_engine import database as db
from aky_job_engine.adapters.storage import storage
from aky_job_engine.pipelines import enrich, packs, registry, tailor
from aky_job_engine.settings import Settings

EXT = Path(__file__).resolve().parents[2] / "extension"
DENIED = psycopg.errors.RaiseException

CHROME = """
(() => {
  const area = (seed) => { const m = { ...seed }; return {
    get: async (k) => (k in m ? { [k]: m[k] } : {}), set: async (o) => { Object.assign(m, o); }, remove: async (k) => { delete m[k]; } }; };
  const listeners = [];
  window.__tab = { id: 1, url: "https://nowhere.example/", active: true };
  window.__page = {}; window.__downloads = []; window.__sent = [];
  window.__go = (url) => { window.__tab = { ...window.__tab, url }; listeners.forEach((f) => f(1, { url }, window.__tab)); };
  window.chrome = {
    storage: { local: area({ aky_ext_config: __CONFIG__ }), session: area({}) },
    tabs: {
      query: async () => [window.__tab],
      sendMessage: async (_id, msg) => {
        window.__sent.push(msg);
        if (msg.type === "AKY_EXTRACT_JOB") return { ok: true, receipt: window.__page.receipt || null,
          job: { url: window.__tab.url, platform: "company_site", restricted: false, title: "Posting", company: "Employer", location: "", description: "" } };
        if (msg.type === "AKY_FILL_FORM") return { ok: true, filled: [1], skipped: [] };
        if (msg.type === "AKY_ATTACH_FILE") return { ok: true, attached: true, filename: msg.file.filename, inputName: "resume" };
        return { ok: false };
      },
      onActivated: { addListener() {} }, onUpdated: { addListener: (f) => listeners.push(f) },
    },
    permissions: { contains: async () => false, request: async () => true },
    scripting: { executeScript: async () => [] },
    runtime: { sendMessage: async (msg) => { window.__downloads.push(msg); return { ok: true }; } },
  };
})();
"""


class World:
    def __init__(self, p, s, conn, store):
        self.p, self.s, self.conn, self.store = p, s, conn, store
        self.jobs = [
            r["job_id"]
            for r in conn.execute(
                "select job_id from cv_variants v join job_postings j on j.id = v.job_id where v.passed and j.status = 'SHORTLISTED' order by job_id"
            )
        ]

    def url(self, job):
        return db.scalar(self.conn, "select url from job_postings where id = %s", (job,))

    def latest(self, job):
        return db.one(
            self.conn, "select * from cv_variants where job_id = %s and passed order by version desc limit 1", (job,)
        )

    def assistant(self, method, path, body=None):
        sql = "select public.aky_assistant(%s, %s, %s) as r"
        return self.p.ask(sql, (method, path, json.dumps(body or {})), self.p.claims())[0]["r"]

    def daily(self, **args):
        return self.p.ask("select public.aky_daily(%s) as r", (json.dumps(args),), self.p.claims())[0]["r"]

    def documents(self, job):
        return self.assistant("GET", f"/v4/assistant/jobs/{job}/documents")["body"]


@pytest.fixture
def world(empty_project, tmp_path, monkeypatch):
    monkeypatch.setenv("SEARCH_AREAS", "ALL")
    monkeypatch.setenv("AKY_VAR_DIR", str(tmp_path / "var"))
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    s = Settings(database_url=empty_project.url)
    with db.connect(s) as conn:
        registry.load(conn)
        demo.pipeline(conn, s)
        store = storage(s)
        enrich.run(conn, s, store)
        conn.execute(
            "insert into storage.objects (bucket_id, name) select 'aky-private', path from cv_files on conflict do nothing"
        )
        # the four shapes of section 38: one employer with several postings, one title twice, one title at another employer
        ids = [r["id"] for r in conn.execute("select id from job_postings where status = 'SHORTLISTED' order by id")]
        a, b = ids[0], ids[1]
        conn.execute(
            "update job_postings t set company_id = f.company_id, title = f.title, location = 'Ankara' from job_postings f where f.id = %s and t.id = %s",
            (a, b),
        )
        for n, job in enumerate(ids):
            conn.execute(
                "update job_postings set url = %s, apply_url = %s where id = %s",
                (f"https://careers.example/jobs?jobId={n}", f"https://careers.example/apply?jobId={n}", job),
            )
        conn.commit()
        yield World(empty_project, s, conn, store)


@pytest.fixture
def panel_page(world, browser):
    """The side panel, signed in, served next to a stand-in of the Data API that hands out the stored files."""
    root = world.s.var_dir / "storage"
    broken: dict[str, bytes] = {}

    class Api(handler(world.p)):  # type: ignore[misc]
        def do_GET(self):
            if m := re.match(r"/storage/v1/object/sign/aky-private/([^?]+)", self.path):
                raw = broken.get(m[1]) or (root / m[1]).read_bytes()
                self.send_response(200)
                for k, v in (("access-control-allow-origin", "*"), ("content-length", str(len(raw)))):
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(raw)
                return
            self.answer(404)

    class Static(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass

    api, api_url = serve(Api)
    site, site_url = serve(functools.partial(Static, directory=str(EXT)))
    page = browser.new_page(viewport={"width": 390, "height": 800})
    config = json.dumps({"supabaseUrl": api_url, "publishableKey": KEY})
    page.add_init_script(CHROME.replace("__CONFIG__", config))
    page.goto(site_url + "/sidepanel.html")
    page.click("#btn-settings-toggle")
    page.fill("#auth-email", EMAIL)
    page.fill("#auth-password", PASSWORD)
    page.click("#btn-sign-in")
    page.wait_for_selector("#mode-badge:has-text('BAĞLI')")
    page.click("#btn-settings-toggle")
    page.broken = broken
    yield page
    page.close()
    api.shutdown()
    site.shutdown()


def scan(page, url):
    page.evaluate("u => window.__go(u)", url)
    page.click("#btn-scan-tab")


def open_job(page, world, job):
    scan(page, world.url(job))
    page.wait_for_selector(f"#job-meta:has-text('#{job}')")
    page.wait_for_selector("[data-act=download-cv_pdf]")


def download(page, kind="cv_pdf"):
    before = page.evaluate("window.__downloads.length")
    page.evaluate("document.querySelector('#docs-status').textContent = ''")
    page.click(f"[data-act=download-{kind}]")
    page.wait_for_function(
        "n => window.__downloads.length > n || document.querySelector('#docs-status').textContent.length > 0",
        arg=before,
    )
    page.wait_for_timeout(100)
    got = page.evaluate("window.__downloads")
    return got[-1] if len(got) > before else None


def sha(download_message):
    import base64

    return hashlib.sha256(base64.b64decode(download_message["url"].split(",", 1)[1])).hexdigest()


def test_every_posting_gets_its_own_files_also_when_company_and_title_are_the_same(world, panel_page):
    assert len(world.jobs) >= 3
    seen = {}
    for job in [*world.jobs, *reversed(world.jobs)]:
        open_job(panel_page, world, job)
        v = world.latest(job)
        for kind in ("cv_pdf", "cover_letter_pdf"):
            got = download(panel_page, kind)
            assert got["filename"] == v["storage_keys"][kind].rsplit("/", 1)[1] and f"_J{job}_" in got["filename"]
            assert sha(got) == v["file_hashes"][kind]
        seen[job] = v["storage_keys"]["cv_pdf"]
    assert len(set(seen.values())) == len(world.jobs)


def test_a_page_that_names_no_posting_shows_none_and_the_old_one_returns_only_by_hand(world, panel_page):
    a = world.jobs[0]
    open_job(panel_page, world, a)
    scan(panel_page, "https://careers.example/jobs?jobId=999999")
    panel_page.wait_for_selector("#page-status:has-text('merkezi sistemde yok')")
    assert panel_page.is_hidden("#panel-bundle") and panel_page.locator("#docs-box button").count() == 0
    panel_page.click("#btn-keep-previous")
    panel_page.wait_for_selector(f"#job-meta:has-text('#{a}')")
    panel_page.click("#btn-complete-app")  # the page is not this posting's: nothing is recorded without a confirmation
    panel_page.wait_for_selector("#page-guard:not(.hidden)")
    assert db.scalar(world.conn, "select count(*) from assisted_results") == 0


def test_a_late_answer_of_the_posting_before_is_dropped(world, panel_page):
    a, b = world.jobs[0], world.jobs[1]
    panel_page.evaluate(
        """id => { const real = window.fetch; window.fetch = async (u, o) => {
             if (String(o?.body || "").includes(`/v4/assistant/jobs/${id}"`)) await new Promise((r) => setTimeout(r, 1200));
             return real(u, o); }; }""",
        a,
    )
    scan(panel_page, world.url(a))
    panel_page.wait_for_timeout(200)
    open_job(panel_page, world, b)
    panel_page.wait_for_timeout(1600)
    assert f"#{b}" in panel_page.inner_text("#job-meta")
    assert f"_J{b}_" in download(panel_page)["filename"]


def test_form_upload_and_result_stop_on_another_postings_page(world, panel_page):
    a, b = world.jobs[0], world.jobs[2]
    open_job(panel_page, world, a)
    panel_page.evaluate("u => window.__go(u)", world.url(b))
    panel_page.wait_for_selector("#page-status:has-text('Sayfa değişti')")
    for button in ("[data-act=upload-cv_pdf]", "#btn-fill-form", "#btn-complete-app"):
        panel_page.click(button)
        panel_page.wait_for_selector(f"#page-guard-text:has-text('başka bir ilana (#{b})')")
        assert panel_page.is_hidden("#btn-confirm-page")
    sent = panel_page.evaluate("window.__sent.map((m) => m.type)")
    assert "AKY_ATTACH_FILE" not in sent and "AKY_FILL_FORM" not in sent
    assert db.scalar(world.conn, "select count(*) from assisted_results") == 0


def test_the_employers_own_form_needs_a_confirmation_then_the_result_is_saved_once(world, panel_page):
    a = world.jobs[0]
    open_job(panel_page, world, a)
    panel_page.evaluate("window.__go('https://ats.example/form/77')")
    panel_page.click("[data-act=upload-cv_pdf]")
    panel_page.wait_for_selector("#btn-confirm-page:not(.hidden)")
    assert panel_page.evaluate("window.__sent.filter((m) => m.type === 'AKY_ATTACH_FILE').length") == 0
    panel_page.click("#btn-confirm-page")
    panel_page.click("[data-act=upload-cv_pdf]")
    panel_page.wait_for_selector("#docs-status:has-text('Doğrulandı')")
    assert f"_J{a}_" in panel_page.evaluate("window.__sent.find((m) => m.type === 'AKY_ATTACH_FILE').file.filename")
    panel_page.click("#btn-complete-app")
    panel_page.wait_for_selector(f"#result-status-msg:has-text('#{a} için sonuç kaydedildi')")
    assert db.scalar(world.conn, "select job_id from assisted_results") == a
    # the same posting again says that it was applied for, and offers no second application
    open_job(panel_page, world, a)
    assert "Tekrar başvurmayın" in panel_page.inner_text("#job-tags")
    assert panel_page.is_disabled("#btn-fill-form") and panel_page.is_disabled("[data-act=upload-cv_pdf]")
    assert panel_page.is_disabled("#btn-complete-app")


def test_a_changed_or_misplaced_file_is_not_used(world, panel_page):
    a, b = world.jobs[0], world.jobs[2]
    open_job(panel_page, world, a)
    path = world.latest(a)["storage_keys"]["cv_pdf"]
    panel_page.broken[path] = b"%PDF-1.4 another file"
    assert download(panel_page) is None and "doğrulanamadı" in panel_page.inner_text("#docs-status")
    panel_page.broken.clear()
    # the database points this posting at the other posting's file
    world.conn.execute(
        "update cv_variants set storage_keys = storage_keys || jsonb_build_object('cv_pdf', %s::text) where id = %s",
        (world.latest(b)["storage_keys"]["cv_pdf"], world.latest(a)["id"]),
    )
    world.conn.commit()
    open_job(panel_page, world, a)
    assert download(panel_page) is None and "doğrulanamadı" in panel_page.inner_text("#docs-status")


def test_an_edited_letter_is_a_new_version_everywhere_and_the_old_file_is_not_offered(world, panel_page):
    a = world.jobs[0]
    first = world.latest(a)
    open_job(panel_page, world, a)
    wording = "Dear Hiring Team,\n\nThis is my own wording of the letter.\n\nKind regards"
    world.daily(job_id=str(a), letter=wording)
    between = world.documents(a)
    assert between["cover_current"] is False and between["cover_letter_text"] == wording
    assert [d["kind"] for d in between["documents"]] == ["cv_docx", "cv_pdf"]
    # the panel still shows the old version: the click fetches the new state and uses nothing old
    assert download(panel_page, "cover_letter_pdf") is None
    panel_page.wait_for_selector("#docs-box:has-text('PDF\\'i hazırlanıyor')")
    assert panel_page.locator("[data-act=download-cover_letter_pdf]").count() == 0

    assert enrich.run(world.conn, world.s, world.store)["edits_scored"] == 1
    world.conn.execute("insert into storage.objects (bucket_id, name) select 'aky-private', path from cv_files on conflict do nothing")  # fmt: skip
    world.conn.commit()
    second = world.latest(a)
    assert second["version"] == first["version"] + 1 and second["letter_edited_info"]["score"] >= 0
    assert second["storage_keys"]["cv_pdf"] != first["storage_keys"]["cv_pdf"]
    assert second["file_hashes"]["cv_pdf"] == first["file_hashes"]["cv_pdf"]  # the CV itself is the very same file
    assert second["file_hashes"]["cover_letter_pdf"] != first["file_hashes"]["cover_letter_pdf"]
    assert hashlib.sha256(world.store.get(first["storage_keys"]["cover_letter_pdf"])).hexdigest() == first["file_hashes"]["cover_letter_pdf"]  # fmt: skip
    # an application that is still open moves to the new version; one that already went out keeps what it was sent with
    for app in world.conn.execute("select state, cv_variant_id from applications where job_id = %s", (a,)).fetchall():
        sent = app["state"] in ("SUBMITTING", "SUBMITTED_UNVERIFIED", "APPLIED_CONFIRMED")
        assert app["cv_variant_id"] == (first["id"] if sent else second["id"])
    assert tailor.reopen_stale(world.conn, True) == 0
    assert set(packs.check(world.conn, world.s, world.store)) == {"SAME_FILES"}
    assert enrich.run(world.conn, world.s, world.store)["edits_scored"] == 0

    open_job(panel_page, world, a)
    got = download(panel_page, "cover_letter_pdf")
    assert sha(got) == second["file_hashes"]["cover_letter_pdf"]
    panel_page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    panel_page.click("[data-act=copy-letter]")
    panel_page.wait_for_selector("#docs-status:has-text('kopyalandı')")
    assert panel_page.evaluate("navigator.clipboard.readText()") == wording

    # back to the automatic letter: again a new version, with the automatic file and not the edited one
    world.daily(job_id=str(a), letter="")
    assert world.documents(a)["cover_current"] is False
    assert enrich.run(world.conn, world.s, world.store)["edits_scored"] == 1
    third = world.latest(a)
    assert third["version"] == second["version"] + 1 and third["letter_edited"] is None
    assert third["file_hashes"]["cover_letter_pdf"] == first["file_hashes"]["cover_letter_pdf"]
    assert world.documents(a)["cover_current"] is True


def test_the_owners_wording_survives_a_rewrite_and_a_sent_letter_is_not_edited(world):
    a = world.jobs[0]
    world.daily(job_id=str(a), letter="My wording.")
    enrich.run(world.conn, world.s, world.store)
    mine = world.latest(a)
    world.conn.execute("update cv_variants set letter_info = letter_info || '{\"v\": \"old\"}' where id = %s", (mine["id"],))  # fmt: skip
    world.conn.commit()
    assert enrich.run(world.conn, world.s, world.store)["letters"] == 1  # the automatic letter was written again
    after = world.latest(a)
    assert after["id"] == mine["id"] and after["file_hashes"] == mine["file_hashes"]
    world.assistant("POST", f"/v4/assistant/jobs/{a}/application-result", {"result": "USER_CONFIRMED"})
    with pytest.raises(DENIED, match="ALREADY_APPLIED"):
        world.daily(job_id=str(a), letter="Too late.")


def test_a_page_is_matched_only_when_it_names_one_posting(world):
    match = lambda url: world.assistant("GET", "/v4/assistant/match", {"url": url})["body"]["job_id"]  # noqa: E731
    a, b = world.jobs[0], world.jobs[1]
    assert match(world.url(a)) == a and match(world.url(a) + "&utm_source=x") == a and match(world.url(b)) == b
    assert match("https://careers.example/jobs?jobId=999999") is None
    assert match("https://careers.example/jobs") is None
    shared = "https://careers.example/all"
    world.conn.execute("update job_postings set apply_url = %s where id in (%s, %s)", (shared, a, b))
    world.conn.execute("update job_postings set url = 'https://spa.example/careers#/job/1' where id = %s", (a,))
    world.conn.execute("update job_postings set url = 'https://www.linkedin.com/jobs/view/4000000001' where id = %s", (b,))  # fmt: skip
    world.conn.commit()
    assert match(shared) is None
    assert match("https://spa.example/careers#/job/1") == a and match("https://spa.example/careers#/job/2") is None
    assert match("https://www.linkedin.com/jobs/search/?currentJobId=4000000001&keywords=x") == b


@pytest.mark.parametrize("width", [360, 390, 430, 768])
def test_the_panel_does_not_scroll_sideways(world, panel_page, width):
    panel_page.set_viewport_size({"width": width, "height": 800})
    open_job(panel_page, world, world.jobs[0])
    assert panel_page.evaluate("document.documentElement.scrollWidth - window.innerWidth") <= 0
