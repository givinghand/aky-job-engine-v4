"""The detailed letter, its score, category and seniority, and the owner's own wording."""

import json

import demo
import pytest

from aky_job_engine import database as db
from aky_job_engine.adapters.storage import storage
from aky_job_engine.pipelines import classify, compose, enrich, integrity, letters, packs, tailor
from aky_job_engine.pipelines.requirements import extract

TR_TEXT = (
    "Proje kontrol uzmanı aranıyor. İş programı ve maliyet kontrolü için raporlama yapacak, ekip ile koordinasyon sağlayacak "
    "bir mühendis olarak bütçe takibi ve risk yönetimi deneyimi olan aday."
)


def test_category_and_seniority_follow_the_title_and_the_duties():
    assert enrich.category("Proje Kontrol Müdürü", "iş programı ve maliyet")[0] == "CONTROLS_OFFICE"
    assert enrich.category("Contracts Manager", "claims and tender")[0] == "COMMERCIAL_CONTRACTS"
    assert (
        enrich.category("Specialist", "project management of an AS/RS warehouse automation EPC project")[0]
        == "PROJECT_ENGINEERING"
    )
    for title, level in (
        ("Kıdemli Proje Müdürü", "SENIOR_MANAGER"), ("Senior Cost Manager", "SENIOR_MANAGER"), ("Proje Direktörü", "DIRECTOR"),
        ("Genel Müdür Yardımcısı", "EXECUTIVE"), ("Planlama Şefi", "LEAD_CHIEF"), ("Teknik Ofis Mühendisi", "ENGINEER"),
        ("İhale Uzmanı", "SPECIALIST"), ("Senior Planner", "SENIOR"), ("Planner", "UNKNOWN"),
    ):  # fmt: skip
        assert enrich.seniority(title) == level, title


def test_every_prepared_posting_gets_a_checked_letter_and_the_pack_can_be_made_again(conn, settings):
    demo.collect(conn)
    classify.run(conn)
    built = tailor.run(conn, settings)["cv_built"]
    store = storage(settings)
    got = enrich.run(conn, settings, store)
    assert got["letters"] == built > 0 and got["letters_failed"] == got["letters_waiting"] == 0
    rows = conn.execute("select * from cv_variants where passed").fetchall()
    for v in rows:
        assert v["letter_info"]["errors"] == [] and 0 < v["letter_info"]["score"] <= 100
        assert v["letter_text"].startswith("Dear Hiring Team,") and "<" not in v["letter_text"]
        assert len(v["letter_text"].split()) > 200 and v["letter_short"]
    page = enrich.numbers(conn)
    assert (
        page["letters"] == page["cv"] > 0
        and page["letters_refused"] == 0
        and sum(page["category"].values()) == page["open"]
    )
    assert packs.check(conn, settings, store) == {"SAME_FILES": built}
    audit = integrity.run(conn, settings, store)
    assert audit["with_documents"] == built
    # the example profile writes shorter letters than the bounds, everything about identity holds
    assert set(audit["problems"]) <= {"LETTER_LENGTH_OUTSIDE_300_450"}
    assert audit["identical"]["cv"]["postings"] == audit["identical"]["letter"]["postings"] == 0
    assert "Acme" not in json.dumps(audit) and b'"job_id"' in store.get(integrity.REPORT)
    assert audit["scores"]["cv"]["highest"] <= 100 and audit["scores"]["letter"]["lowest"] > 0
    assert enrich.run(conn, settings, store)["letters"] == 0
    assert (
        db.scalar(
            conn,
            "select count(*) from job_postings where status = 'SHORTLISTED' and (category is null or seniority is null)",
        )
        == 0
    )
    conn.execute(
        "update cv_variants set letter_edited = 'Benim metnim.', letter_edited_info = null where id = %s",
        (rows[0]["id"],),
    )
    assert enrich.run(conn, settings, store)["edits_scored"] == 1
    assert db.scalar(conn, "select letter_edited from cv_variants where id = %s", (rows[0]["id"],)) == "Benim metnim."


def test_a_turkish_posting_gets_turkish_only_with_the_owners_sentences(monkeypatch, settings):
    title = "Proje Kontrol Uzmanı"
    req = extract(title, TR_TEXT)
    lines, language = letters.compose_letter("Acme", title, "PROJECT_CONTROLS_PMO", req, TR_TEXT)
    assert language == "en"
    assert any(
        "Türkçe" in r for r in letters.quality(letters.plain(lines), "Acme", title, req, "en", TR_TEXT)["reasons"]
    )
    sentences = {
        letters.key_of(f["text"]): f"Örnek deneyim cümlesi {chr(65 + i)}."
        for i, f in enumerate(x for x in compose.facts().values() if x["type"] in ("bullet", "impact"))
    }
    monkeypatch.setattr(letters, "turkish_facts", lambda: sentences)
    lines, language = letters.compose_letter("Acme", title, "PROJECT_CONTROLS_PMO", req, TR_TEXT)
    assert language == "tr" and lines[0].text == "Sayın İşe Alım Yetkilisi,"
    assert letters.checked(lines, "Acme", title) == []


@pytest.mark.parametrize("family", list(compose.FAMILY_TAGS))
def test_the_english_letter_passes_the_gate_for_every_family(family):
    text = "Project controls, cost reporting, contract claims, tender evaluation, Primavera P6 schedules and risk management."
    req = extract("Manager", text)
    lines, _ = letters.compose_letter("Acme", "Manager", family, req, text)
    assert letters.checked(lines, "Acme", "Manager") == []
    assert 220 <= sum(len(x.text.split()) for x in lines) <= 450


def test_two_postings_of_one_kind_of_work_do_not_get_one_letter():
    base = "Project controls, cost reporting, Primavera P6 schedules, tender evaluation and risk management."
    req = extract("Project Controls Manager", base)
    one, _ = letters.compose_letter(
        "Acme", "Project Controls Manager", "PROJECT_CONTROLS_PMO", req, base, "Doha, Qatar"
    )
    two, _ = letters.compose_letter("Acme", "Project Controls Manager", "PROJECT_CONTROLS_PMO", req, base, "Leeds, UK")
    assert "in Doha, Qatar" in letters.plain(one) and letters.plain(one) != letters.plain(two)
    assert letters.place_of("London; Paris") == "the United Kingdom and France"
    assert letters.place_of("Remote") == ""
    assert letters.fields_of("Rail and metro works. The rail programme.") == ["rail"]
    assert letters.place_of("Riyadh, Saudi Arabia (On-site)") == "Riyadh, Saudi Arabia"
    facts = [
        {"fact_id": "a", "text": "Recorded subcontractor variations", "tags": []},
        {"fact_id": "b", "text": "Led the tunnel commissioning team", "tags": []},
    ]
    weights = compose.posting_weight(facts, "Commissioning Manager", "Tunnel commissioning works")
    assert weights["b"] > weights["a"]
