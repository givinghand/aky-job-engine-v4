import copy
import io
import re

import pytest
from pypdf import PdfReader

from aky_job_engine.adapters import documents as docs
from aky_job_engine.pipelines import compose, validate
from aky_job_engine.pipelines.requirements import extract
from aky_job_engine.pipelines.tailor import file_stem
from aky_job_engine.settings import Settings, config, data

TEXTS = [
    ("Project Controls Manager", "earned value, budget, cost reporting, change orders, dashboards"),
    ("Cost Engineer", "cost control, value engineering, budget, BIM, SAP, invoices"),
    ("Contracts Manager", "contract administration, claims, disputes, subcontract agreements, negotiation"),
    ("Bid Manager", "tender, bids, proposals, RFP, procurement, vendors, cash flow, risk"),
    ("Planning Engineer", "Primavera P6, schedule, critical path, KPIs, baseline, FIDIC"),
]
S = Settings(candidate_email="person@example.com", candidate_phone="+90 000")


def make(title, text, family):
    req = extract(title, text)
    return compose.cv(family, req, S, title, text), compose.letter("Acme", title, family, req)


ALL = [(t, x, f) for (t, x), f in zip(TEXTS, compose.FAMILY_TAGS, strict=True)]


@pytest.mark.parametrize(("title", "text", "family"), ALL)
def test_every_family_passes_the_gate_and_reads_back(title, text, family):
    cv, letter = make(title, text, family)
    report = validate.document(cv, letter, title, text, "Acme")
    assert report["passed"], report
    want = validate.flat(cv)
    pdf = docs.cv_pdf(cv)
    assert docs.check_pdf(pdf, want, 3) == []
    assert docs.check_docx(docs.cv_docx(cv), want) == []
    assert docs.check_pdf(docs.letter_pdf(cv, letter), [x.text for x in letter], 1) == []
    assert {"mailto:person@example.com", "https://example.com/alex"} <= docs.links(pdf)
    assert docs.cv_pdf(cv) == pdf  # same input, same bytes


def test_cover_stays_first_and_complete():
    pages = [p.extract_text() for p in PdfReader(io.BytesIO(docs.cv_pdf(make(*ALL[2])[0]))).pages]
    assert len(pages) == 3
    cover = compose.squash(pages[0])
    for text in ("Civil Engineer (BSc)", "PROJECT CONTROLS", "COST CONTROL", "CONTRACTS", "TENDERS", "+90 000", "person@example.com"):  # fmt: skip
        assert compose.squash(text) in cover
    assert cover.rindex("contracts/tenders") < cover.rindex("projectcontrols/costcontrol")  # this job's area leads


def test_stored_cover_holds_no_phone_or_mail():
    reader = PdfReader(docs.cover_file())
    assert not re.search(r"@|\+\s*9\s*0", reader.pages[0].extract_text())
    assert not any(u.startswith(("tel:", "mailto:")) for u in docs.links(docs.cover_file().read_bytes()))


def test_one_changed_word_changes_the_master_fingerprint(monkeypatch):
    before = validate.master_hash()
    changed = copy.deepcopy(data("achievements"))
    changed[1]["text"] += " "
    real = validate.data
    monkeypatch.setattr(validate, "data", lambda n: changed if n == "achievements" else real(n))
    assert validate.master_hash() != before


def test_only_additions_differ_between_two_postings():
    a, b = make(*ALL[0])[0], make(*ALL[3])[0]
    assert validate.master_errors(a) == validate.master_errors(b) == []
    assert set(validate.flat(a)) ^ set(validate.flat(b)) <= {
        x
        for d in (a, b)
        for x in (
            d.target,
            compose.upper(d.target),
            *d.focus_terms,
            *(t for g in d.added.values() for t in g),
            *(n.text for n in d.role_note),
        )
    }


def test_posting_terms_are_present_and_unsupported_ones_claim_no_experience():
    title = "Contracts Manager"
    text = "FIDIC contract administration, Aconex, extension of time, delay analysis, commissioning, PMP, chartered engineer"
    cv, letter = make(title, text, "CONTRACTS_COMMERCIAL")
    assert {
        "FIDIC",
        "Oracle Aconex",
        "Delay Analysis",
        "Contract Administration",
        "Contract Management",
        "Commissioning",
    } == set(cv.focus_terms)
    assert cv.added == {"Commercial & Contracts": ["Extension of Time (EOT)"]}
    body = " ".join(p.extract_text() for p in PdfReader(io.BytesIO(docs.cv_pdf(cv))).pages[1:])
    assert compose.squash(f"{compose.FOCUS_HEADING}: {', '.join(cv.focus_terms)}.") in compose.squash(body)
    assert "FIDIC" not in " ".join(x.text for x in letter)
    assert not re.search(r"PMP|[Cc]hartered", body)  # a certificate is a fact, not a search term


def test_turkish_posting_gets_the_turkish_spelling():
    text = "Projelerimiz için hakediş ve iş programı deneyimi olan, süre uzatımı ile hak talebi konularında bilgili mühendis aranan"
    cv, _ = make("Planlama Mühendisi", text, "TECHNICAL_ADVISORY_EPCM")
    shown = " ".join(validate.flat(cv))
    assert all(
        x in shown for x in ("Progress Payments (Hakediş)", "Project Scheduling (İş Programı)", "PLANLAMA MÜHENDİSİ")
    )


@pytest.mark.parametrize(
    ("title", "clean"),
    [
        ("Innovative Planning Manager (Data Centres/High-tech) - Germany (Hybrid)", "Innovative Planning Manager"),
        ("Cost Manager, Istanbul", "Cost Manager"),
        ("Contracts & Commercial Manager", "Contracts & Commercial Manager"),
        ("Senior Project Controls Manager", "Senior Project Controls Manager"),
        ("Bid/Tender Engineer", "Bid/Tender Engineer"),
        ("(Hybrid)", "(Hybrid)"),
    ],
)
def test_target_title(title, clean):
    assert compose.target_title(title) == clean


def test_title_that_v18_already_has_is_not_repeated():
    cv, letter = make("Project Controls Manager", TEXTS[0][1], "PROJECT_CONTROLS_PMO")
    assert cv.target == "" and validate.document(cv, letter, "Project Controls Manager", TEXTS[0][1], "Acme")["passed"]


@pytest.mark.parametrize(
    "tamper",
    [
        lambda d: setattr(d, "summary", d.summary.replace(" (BSc)", "")),
        lambda d: setattr(d, "headline", "PROJECT CONTROLS"),
        lambda d: setattr(d.roles[0], "title", "Project Controls Director"),
        lambda d: setattr(d.roles[1], "dates", "May 2020 – Dec 2024"),
        lambda d: d.education.__setitem__(0, "M.S., Construction Management — Example University | 2025"),
        lambda d: setattr(d.roles[0].bullets[0], "text", "Saved EUR 99M for Northwind Contracting."),
        lambda d: d.roles[0].bullets.pop(),
        lambda d: setattr(d.roles[0], "bullets", d.roles[1].bullets),
        lambda d: d.impacts.pop(),
        lambda d: d.competencies[0][1].pop(),
        lambda d: d.focus_terms.append("PMP"),
        lambda d: d.added.update({"Cost, Risk & Cash Flow": ["Unifier"]}),
        lambda d: d.cover_focus.pop(),
    ],
)
def test_any_change_to_the_master_is_blocked(tamper):
    cv, letter = make(*ALL[1])
    cv = copy.deepcopy(cv)
    tamper(cv)
    assert not validate.document(cv, letter, *ALL[1][:2], "Acme")["passed"]


def test_worst_case_still_fits_two_body_pages():
    terms = config("ats_terms")["terms"]
    text = "ve için ile olarak aranan mühendis " + " ".join(f"{t.get('tr', '')} {t['t']}" for t in terms)
    cv, _ = make("Senior Contracts, Commercial and Procurement Operations Manager", text, "CONTRACTS_COMMERCIAL")
    assert len(cv.focus_terms) + sum(map(len, cv.added.values())) == config("policy")["ats_max_added_terms"]
    assert "TOO_MANY_PAGES" not in docs.check_pdf(docs.cv_pdf(cv, 9.5, 0.96), [], 3)


def test_file_names_follow_the_report():
    stem = file_stem("ENKA İnşaat A.Ş.", "Planlama Mühendisi", 27)
    assert stem == "Alex_Example_ENKA_Insaat_A_S_Planlama_Muhendisi_J27"
    assert file_stem("ENKA İnşaat A.Ş.", "Planlama Mühendisi", 26) != stem
