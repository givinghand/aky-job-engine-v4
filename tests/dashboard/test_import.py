"""JSON import on the panel: only the owner, checked and deduplicated, prepared by the usual chain, nothing sent."""

import json
import uuid

import psycopg
import pytest
from test_panel import ready, sign_in, tab  # noqa: F401

from aky_job_engine import database as db
from aky_job_engine.pipelines import classify, intake, tailor
from aky_job_engine.settings import Settings

TEXT = (
    "We are hiring a Project Controls Manager in Istanbul for an EPC programme. You lead cost control, planning, "
    "earned value reporting and contract administration with the PMO. Requirements: civil engineering degree and "
    "ten years in construction project controls. " * 2
)
LINKEDIN = "https://www.linkedin.com/jobs/view/4000000001"
KARIYER = "https://www.kariyer.net/is-ilani/ornek-insaat-proje-kontrol-uzmani-4000002"


def job(url=LINKEDIN, **more):
    return {"title": "Project Controls Manager", "employer": "Ornek EPC", "url": url, "location": "Istanbul"} | more


def send(p, claims, items, run=False, request=None):
    sql = "select public.aky_owner('import_discovery_json', %s, %s) as r"
    args = {"items": items, "run": run, "confirm": True}
    return p.ask(sql, (json.dumps(args), request or uuid.uuid4()), claims)[0]["r"]


def drain(p):
    with db.connect(Settings(database_url=p.url)) as c:
        counts = intake.drain(c)
        classify.run(c)
    return counts


def row(p, sql, *args):
    with p.admin() as c:
        return c.execute(sql, args).fetchone()


def outward(p):
    return row(
        p,
        """select (select count(*) from aky.outreach where not dry_run) as mails,
            (select count(*) from aky.applications where not dry_run) as applications,
            (select count(*) from aky.approved_scope) as approvals""",
    )


def test_counts_duplicates_invalid_and_missing_text(project, monkeypatch, tmp_path):
    monkeypatch.setenv("AKY_VAR_DIR", str(tmp_path))
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    me, before = project.claims(), outward(project)
    items = [
        job(full_text=TEXT, fit_score=91, salary_info="x", work_model="Hybrid", published_at="2027-01-01"),
        job("https://tr.linkedin.com/jobs/view/pcm-at-ornek-4000000001?trk=abc"),  # the same posting again
        job(
            KARIYER + " (kariyer.net ilan sayfası)", company="Ornek Insaat", employer=None, title="Proje Kontrol Uzmanı"
        ),
        job("firma sitesinden başvurulur"),
        job("https://ornek.example/jobs?gh_jid=1", title="Planning Manager", full_text=TEXT),
        job("https://ornek.example/jobs?gh_jid=2", title="Senior Cost Manager", full_text=TEXT + " cost"),
        "not a posting",
    ]
    r = send(project, me, items, run=True)
    assert {k: r[k] for k in ("total", "new", "duplicate", "updated", "needs_text", "invalid", "queued")} == {
        "total": 7, "new": 4, "duplicate": 1, "updated": 0, "needs_text": 1, "invalid": 2, "queued": 4}  # fmt: skip
    assert [e["code"] for e in r["errors"]] == ["BAD_URL", "NOT_AN_OBJECT"]
    assert r["run"] == "NEXT_SCHEDULED_RUN"
    kept = row(project, "select url, details from aky.intake_inbox where channel = 'kariyer.net'")
    assert kept["url"] == KARIYER and "ilan sayfası" in kept["details"]["url_note"]

    assert drain(project)["new"] == 4
    one = row(
        project, "select * from aky.job_postings where source_id = 'alert:linkedin' and external_id = '4000000001'"
    )
    assert one["status"] == "SHORTLISTED" and one["workplace_type"] == "Hybrid" and one["published_at"]
    # the usual chain takes it from here: the CV and cover letter of this posting
    with db.connect(Settings(database_url=project.url)) as c:
        tailor.run(c, Settings(database_url=project.url), 20)
    pack = row(project, "select passed, storage_keys from aky.cv_variants where job_id = %s", one["id"])
    assert pack["passed"] and {"cv_pdf", "cover_letter_pdf"} <= set(pack["storage_keys"])
    text_less = row(project, "select status, description from aky.job_postings where source_id = 'alert:kariyer.net'")
    assert text_less["status"] == "REVIEW_REQUIRED" and not text_less["description"]
    two = row(
        project, "select count(*) as n from aky.job_postings where url like %s and duplicate_of is null", "%gh_jid%"
    )
    assert two["n"] == 2

    again = send(project, me, items)
    assert (again["new"], again["updated"], again["duplicate"], again["queued"]) == (0, 0, 5, 0)
    # the full text arrives later; the kariyer statistic about other candidates is not taken as the employer's salary
    stats = "\nAdayların maaş beklentisi\n40.000 TL - 50.000 TL"
    full = send(
        project, me, [job(KARIYER, title="Proje Kontrol Uzmanı", employer="Ornek Insaat", full_text=TEXT + stats)]
    )
    assert (full["updated"], full["queued"], full["needs_text"]) == (1, 1, 0)
    assert drain(project)["updated"] == 1
    done = row(project, "select description from aky.job_postings where source_id = 'alert:kariyer.net'")["description"]
    assert "earned value" in done and "50.000" not in done
    assert outward(project) == before


def test_text_completes_a_posting_another_source_listed(project):
    old = row(
        project,
        """update aky.job_postings set description = null, status = 'REVIEW_REQUIRED' where id =
             (select min(id) from aky.job_postings where apply_url like 'https://%%' and duplicate_of is null and status <> 'CLOSED')
           returning id, apply_url""",
    )
    r = send(project, project.claims(), [job(old["apply_url"], full_text=TEXT)])
    assert r["updated"] == 1
    drain(project)
    got = row(project, "select description from aky.job_postings where id = %s", old["id"])["description"]
    assert "earned value" in got


def test_only_the_owner_and_a_request_counts_once(project):
    me, rid = project.claims(), uuid.uuid4()
    first = send(project, me, [job()], request=rid)
    assert send(project, me, [job()], request=rid) == first
    for claims in (project.claims(project.stranger()), {"role": "authenticated"}):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            send(project, claims, [job()])
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        project.ask("select aky.owner_import('{}')", (), me)
    with pytest.raises(psycopg.errors.RaiseException, match="BAD_IMPORT"):
        send(project, me, [job()] * 51)
    with pytest.raises(psycopg.errors.RaiseException, match="BAD_ARGUMENTS"):
        project.ask("select public.aky_owner('stop', %s, %s)", (json.dumps({"x": "y" * 5000}), uuid.uuid4()), me)


def test_file_and_paste_in_the_panel(project, panel, tab, tmp_path):  # noqa: F811
    url, page = panel(project), tab()
    sign_in(page, url)
    ready(page)
    page.goto(f"{url}#/ilanlar")
    ready(page)
    page.get_by_role("button", name="İlanları İçe Aktar").click()
    file = tmp_path / "gemini.json"
    many = [job(f"https://www.linkedin.com/jobs/view/50000000{i:02d}", full_text=TEXT) for i in range(30)]
    file.write_text(json.dumps({"metadata": {"source": "Gemini"}, "jobs": many}), encoding="utf-8")
    page.get_by_label("JSON dosyası").set_input_files(str(file))
    page.get_by_role("button", name="İçe aktar", exact=True).click()
    page.get_by_text("Aktarım sonucu").wait_for()
    assert page.locator(".tiles .tile b").all_inner_texts() == ["30", "30", "0", "0", "0", "0", "0", "30"]
    page.get_by_label("veya JSON metnini yapıştır").fill("```json\n" + json.dumps(many[:2]) + "\n```")
    page.get_by_role("button", name="İçe aktar", exact=True).click()
    page.get_by_text("Kuyruğa yeni iş eklenmedi.").wait_for()
    assert page.locator(".tiles .tile b").all_inner_texts() == ["2", "0", "2", "0", "0", "0", "0", "0"]
    page.get_by_label("veya JSON metnini yapıştır").fill("{broken")
    page.get_by_role("button", name="İçe aktar", exact=True).click()
    page.get_by_text("Metin geçerli bir JSON değil.").wait_for()
