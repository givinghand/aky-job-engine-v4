"""The list of postings and the posting's page: filters, documents, letter, application, screen widths."""

import hashlib
import json
import os
import re

import pytest
from conftest import STUB_PDF
from test_assistant import world  # noqa: F401
from test_panel import ready, sign_in, tab  # noqa: F401

from aky_job_engine.adapters.storage import storage
from aky_job_engine.pipelines import enrich, facts

OUT = os.environ.get("SHOTS")  # a folder for screenshots, for a person to look at

# A stand-in for the facts of every posting (the data migration brings the real one): the invented postings as they are,
# and many more, so that filters are seen to work on the whole list and not on the shown part.
FACTS = """
create or replace function public.aky_job_facts() returns jsonb language sql security definer set search_path = aky as $$
  select jsonb_build_object('items', coalesce(jsonb_agg(x), '[]')) from (
    select j.id as job_id, j.title, c.legal_name as company, j.location, 'TR' as country, 'İstanbul' as city, 'TR' as region,
      j.status, null as status_reason, 'PROJECT_CONTROLS' as work_area, 'MANAGER' as seniority, 'HYBRID' as work_model,
      j.url, j.apply_url, j.source_id as source, 'COMPANY_SITE' as platform, 92 as score, j.first_seen_at, j.published_at, 'DAY' as published_precision
    from job_postings j join companies c on c.id = j.company_id
    union all
    select 100000 + n, 'Invented Planner ' || n, 'Invented Company ' || (n %% 7), 'Dubai', 'AE', 'Dubai', 'ME',
      case when n %% 3 = 0 then 'FILTERED_OUT' when n %% 3 = 1 then 'REVIEW_REQUIRED' else 'SHORTLISTED' end,
      case when n %% 3 = 0 then 'Saha ağırlıklı' end, 'PLANNING', 'ENGINEER', 'ONSITE',
      'https://www.linkedin.com/jobs/view/' || n, null, 'manual:owner', 'LINKEDIN', 40 + n %% 40, now() - interval '1 day',
      case when n %% 2 = 0 then now() - interval '120 days' end, case when n %% 2 = 0 then 'APPROXIMATE' else 'UNKNOWN' end
    from generate_series(1, %s) n) x
$$;
grant execute on function public.aky_job_facts() to authenticated;
"""


@pytest.fixture
def portal(world, panel, tab):  # noqa: F811
    project, conn, settings = world
    enrich.run(conn, settings, storage(settings))
    digest = hashlib.sha256(STUB_PDF).hexdigest()
    conn.execute(
        """update cv_variants set file_hashes = jsonb_build_object('cv_pdf', %s::text, 'cover_letter_pdf', %s::text),
        storage_keys = jsonb_build_object('cv_pdf', 'jobs/'||job_id||'/v'||version||'/cv_j'||job_id||'.pdf',
          'cover_letter_pdf', 'jobs/'||job_id||'/v'||version||'/letter_j'||job_id||'.pdf')""",
        (digest, digest),
    )
    conn.execute(
        """insert into storage.objects (bucket_id, name) select 'aky-private', k.value from cv_variants v, jsonb_each_text(v.storage_keys) k"""
    )
    conn.execute(FACTS % 200)
    conn.commit()
    url = panel(project)

    def start(**how):
        page = tab(**how)
        sign_in(page, url)
        ready(page)
        return page

    return start, url, conn


def open_jobs(conn):
    """Suitable postings nobody has applied to: what the default view is about."""
    return [
        r["job_id"]
        for r in conn.execute(
            """select a.job_id from assisted_jobs() a join cv_variants v on v.job_id = a.job_id and v.passed
            where a.application_status = 'NOT_APPLIED' order by a.job_id"""
        ).fetchall()
    ]


def rows(page):
    return page.locator("table.jobs tbody tr")


def test_the_default_view_and_filters_work_on_every_posting(portal):
    start, url, conn = portal
    page = start()
    page.get_by_role("button", name="Tüm ilanlar").click()
    total = conn.execute("select count(*) as n from job_postings").fetchone()["n"] + 200
    assert page.get_by_role("status").filter(has_text="ilan").inner_text() == f"{total} ilan, ilk 50 gösteriliyor"
    page.get_by_role("button", name="Daha fazla göster").click()
    assert rows(page).count() == 100
    page.get_by_text("Filtreler", exact=True).click()
    page.locator("details.facet", has_text="Ülke").locator("summary").click()
    page.get_by_role("checkbox", name="Birleşik Arap Emirlikleri").check()
    assert page.get_by_role("status").filter(has_text="ilan").inner_text().startswith("200 ilan")
    page.locator("details.facet", has_text="İlan durumu").locator("summary").click()
    page.get_by_role("checkbox", name="Düşük uyum").check()
    assert page.get_by_role("status").filter(has_text="ilan").inner_text().startswith("66 ilan")
    assert "Saha ağırlıklı" in rows(page).first.inner_text()
    page.get_by_label("Yayın tarihi").select_option("unknown")
    assert page.get_by_role("status").filter(has_text="ilan").inner_text().startswith("33 ilan")
    assert "Bilinmiyor" in rows(page).first.inner_text()
    page.get_by_label("Yayın tarihi").select_option("older")
    assert "yaklaşık 4 ay önce" in rows(page).first.inner_text()
    page.reload()  # the choices stay
    ready(page)
    assert page.get_by_role("status").filter(has_text="ilan").inner_text().startswith("33 ilan")
    page.get_by_role("button", name="Filtreleri temizle").first.click()
    page.get_by_label("Ara", exact=True).fill("invented planner 199")
    assert rows(page).count() == 1
    assert (
        rows(page).get_by_role("link", name="LinkedIn").get_attribute("href")
        == "https://www.linkedin.com/jobs/view/199"
    )
    page.get_by_text("denetim verisi ve eklenti").click()
    with page.expect_download() as got:
        page.get_by_role("button", name="Denetim verisi (jobs_audit.json)").click()
    audit = json.loads(got.value.path().read_text(encoding="utf-8"))
    assert got.value.suggested_filename == "jobs_audit.json" and len(audit["jobs"]) == total and audit["generated_at"]


def test_each_posting_gives_its_own_letter_and_its_own_file(portal):
    start, url, conn = portal
    page = start()
    page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    first, second = open_jobs(conn)[:2]
    for job in (first, second, first):
        row = page.locator(f"tr[data-job='{job}']")
        row.get_by_role("button", name="Ön yazı metnini kopyala").click()
        row.get_by_text("Kopyalandı").wait_for()
        want = conn.execute("select letter_text from cv_variants where job_id = %s and passed", (job,)).fetchone()
        assert page.evaluate("navigator.clipboard.readText()") == want["letter_text"]
        with page.expect_download() as got:
            row.get_by_role("button", name="CV PDF indir").click()
        assert got.value.suggested_filename == f"cv_j{job}.pdf"
        with page.expect_download() as got:
            row.get_by_role("button", name="Ön yazı PDF indir").click()
        assert got.value.suggested_filename == f"letter_j{job}.pdf"


def test_a_version_made_since_the_page_was_loaded_is_the_one_handed_out(portal):
    start, url, conn = portal
    page = start()
    page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    job = open_jobs(conn)[0]
    conn.execute(
        """update cv_variants set letter_edited = 'Newer wording', letter_edited_info = '{"score":80}',
        storage_keys = jsonb_set(storage_keys, '{cv_pdf}', to_jsonb('jobs/'||job_id||'/v9/cv_new.pdf')) where job_id = %s""",
        (job,),
    )
    conn.execute("insert into storage.objects (bucket_id, name) select 'aky-private', storage_keys->>'cv_pdf' from cv_variants where job_id = %s", (job,))  # fmt: skip
    conn.commit()
    row = page.locator(f"tr[data-job='{job}']")
    row.get_by_role("button", name="Ön yazı metnini kopyala").click()
    row.get_by_text("Kopyalandı").wait_for()
    assert page.evaluate("navigator.clipboard.readText()") == "Newer wording"
    with page.expect_download() as got:
        row.get_by_role("button", name="CV PDF indir").click()
    assert got.value.suggested_filename == "cv_new.pdf"


def test_a_file_that_does_not_prove_itself_is_not_handed_out(portal):
    start, url, conn = portal
    page = start()
    job = open_jobs(conn)[0]
    conn.execute("update cv_variants set file_hashes = jsonb_set(file_hashes, '{cv_pdf}', to_jsonb(repeat('0', 64))) where job_id = %s", (job,))  # fmt: skip
    conn.commit()
    row = page.locator(f"tr[data-job='{job}']")
    downloads = []
    page.on("download", lambda d: downloads.append(d))
    row.get_by_role("button", name="CV PDF indir").click()
    row.get_by_text("Bu ilanın belgesi doğrulanamadı. Yeniden hazırlanıyor.").wait_for()
    assert downloads == []
    assert (
        conn.execute("select count(*) as n from cv_variants where job_id = %s and passed", (job,)).fetchone()["n"] == 0
    )
    page.reload()
    ready(page)
    assert "CV: Yeniden üretiliyor" in row.inner_text() or "CV: Doğrulanamadı" in row.inner_text()
    assert row.get_by_role("button", name="CV PDF indir").is_disabled()


def test_the_letter_is_edited_on_the_posting_page_and_copied_without_the_clipboard_too(portal):
    start, url, conn = portal
    page = start()
    job = open_jobs(conn)[0]
    page.goto(f"{url}#/ilan/{job}")
    ready(page)
    area = page.get_by_label("Ön yazı metni")
    assert area.input_value().startswith("Dear Hiring Team,")
    assert page.get_by_role("button", name="Kaydet", exact=True).is_disabled()
    area.fill("My own wording of this letter.")
    page.get_by_role("button", name="Kaydet", exact=True).click()
    page.get_by_text("Kaydedildi.").wait_for()
    page.get_by_text("PDF yeni metinle hazırlanıyor").first.wait_for()
    assert page.get_by_role("button", name="Ön yazı PDF indir").is_disabled()
    assert area.input_value() == "My own wording of this letter."
    # A browser that refuses the clipboard: the text stands selected in a box.
    page.evaluate(
        """() => { const no = () => Promise.reject(new Error('NO')); navigator.clipboard.write = no; navigator.clipboard.writeText = no; }"""
    )
    page.get_by_role("button", name="Ön yazıyı kopyala").click()
    assert page.get_by_label("Kopyalanacak metin").input_value() == "My own wording of this letter."


def test_an_application_is_recorded_for_that_posting_only(portal):
    start, url, conn = portal
    page = start()
    first, second = open_jobs(conn)[:2]
    page.once("dialog", lambda d: d.accept())
    page.locator(f"tr[data-job='{first}']").get_by_role("button", name="Başvurdum").click()
    page.locator(f"tr[data-job='{first}']").wait_for(state="detached")
    assert page.locator(f"tr[data-job='{second}']").count() == 1
    got = conn.execute("select job_id from assisted_results").fetchall()
    assert [r["job_id"] for r in got] == [first]
    page.get_by_role("button", name="Başvurulanlar").click()
    assert "Başvuruldu" in page.locator(f"tr[data-job='{first}']").inner_text()


@pytest.mark.parametrize("width", [360, 390, 430, 768, 1366])
def test_the_list_and_the_page_fit_the_width_and_name_no_simulation(portal, width):
    start, url, conn = portal
    job = open_jobs(conn)[0]
    for theme in ("light", "dark"):
        page = start(viewport={"width": width, "height": 900}, color_scheme=theme)
        for name, path in (("ilanlar", "basvuru"), ("ilan", f"ilan/{job}"), ("ozet", "ozet"), ("mudahale", "mudahale")):
            page.goto(f"{url}#/{path}")
            ready(page)
            page.wait_for_timeout(300)
            assert page.evaluate("document.documentElement.scrollWidth - innerWidth") <= 0, name
            text = page.locator("body").inner_text()
            assert not any(w in text for w in ("Simülasyon", "simülasyon", "undefined", "NaN", "[object")), name
            if OUT:
                page.screenshot(path=f"{OUT}/{name}-{width}-{theme}.png")
        if width < 900:  # the rest of the menu stands behind one button
            page.get_by_role("button", name="Diğer").click()
            page.get_by_role("link", name="Ayarlar").click()
            page.wait_for_url("**#/ayarlar")


def test_the_facts_of_the_database_are_shown_as_words(world, panel, tab):  # noqa: F811
    """The real aky_job_facts, not the stand-in: every code it returns has a Turkish name on the panel."""
    project, conn, _ = world
    # invented addresses of the demo are "test postings" to the facts, so they get ones that look real
    conn.execute(
        "update job_postings set url = 'https://jobs.lever.co/invented/' || id, apply_url = 'https://jobs.lever.co/invented/' || id || '/apply'"
    )
    facts.run(conn)
    conn.commit()
    url, page = panel(project), tab()
    sign_in(page, url)
    page.get_by_role("button", name="Tüm ilanlar").click()
    got = conn.execute("select count(*) as n from job_facts()").fetchone()["n"]
    assert got >= 8
    assert page.get_by_role("status").filter(has_text="ilan").inner_text() == f"{got} ilan"
    text = page.locator("table.jobs").inner_text()
    assert not re.search(r"\b[A-Z]{3,}_[A-Z_]+\b|\b(UNKNOWN|ENGINEER|MANAGER|ONSITE|HYBRID|SHORTLISTED)\b", text), text
    assert "Düşük uyum" in text and "saha ağırlıklı" in text and "Uygun\nUygun" not in text
    if OUT:
        page.screenshot(path=f"{OUT}/tum-ilanlar-gercek-alanlar.png", full_page=True)


def test_the_letter_of_an_application_that_went_out_cannot_be_changed(portal):
    start, url, conn = portal
    job = conn.execute(
        """select a.job_id from applications a join cv_variants v on v.job_id = a.job_id and v.passed
        where not a.dry_run and a.state = 'APPLIED_CONFIRMED' limit 1"""
    ).fetchone()["job_id"]
    conn.execute("update cv_variants set letter_text = 'Sent wording' where job_id = %s", (job,))
    conn.commit()
    page = start()
    page.goto(f"{url}#/ilan/{job}")
    ready(page)
    assert page.get_by_label("Ön yazı metni").get_attribute("readonly") is not None
    assert page.get_by_role("button", name="Kaydet", exact=True).count() == 0
    page.get_by_text("gönderilen belgenin metni değiştirilmez").wait_for()
