import pytest

from aky_job_engine.pipelines.classify import prefilter, score, version

BODY = (
    "We deliver construction and infrastructure projects for energy clients. Cost control, reporting, forecast and "
    "Primavera P6 schedules in a hybrid office role with stakeholders. 5+ years of experience. " * 3
)


@pytest.mark.parametrize(
    "title",
    ["Site Manager", "Senior Site Engineer", "Quantity Surveyor", "Senior QS", "Installation Supervisor", "Shift Manager",
     "Field Engineer", "Construction Superintendent", "Takeoff Specialist", "Metraj Mühendisi", "Şantiye Şefi", "Saha Mühendisi",
     "Construction Manager", "Demand Planner", "Software Engineer, Project Controls"],
)  # fmt: skip
def test_excluded_titles(title):
    assert prefilter(title)
    assert score(title, BODY, "Istanbul", None).status == "FILTERED_OUT"


@pytest.mark.parametrize(
    "title",
    ["Project Controls Engineer", "Commercial Manager", "Contracts Manager", "Bid Manager", "Cost Engineer", "PMO Lead",
     "Tender Manager", "Planning Engineer", "Proje Kontrol Mühendisi", "İhale Yöneticisi", "Sözleşme Yönetimi Uzmanı",
     "Practical Project & PMO Planner"],
)  # fmt: skip
def test_target_titles_shortlisted_in_istanbul(title):
    assert score(title, BODY, "Istanbul, Türkiye", "hybrid").status == "SHORTLISTED"


def test_quantity_mention_does_not_reject_commercial_role():
    s = score(
        "Commercial Manager",
        BODY + " Includes subcontract quantity reconciliation and bills of quantities.",
        "Istanbul",
        None,
    )
    assert s.status == "SHORTLISTED"


def test_quantity_focus_rejects_even_with_a_good_title():
    s = score(
        "Cost Engineer",
        BODY + " Quantity take-off daily. Prepare takeoffs. Quantity survey. Measure quantities.",
        "Istanbul",
        None,
    )
    assert "QUANTITY_FOCUS" in s.rejected


def test_site_focus_rejects():
    text = BODY + " Daily site supervision, installation supervision, 100% on-site, travel up to 80%."
    assert "SITE_FOCUS" in score("Project Manager", text, "Istanbul", None).rejected


def test_sponsorship_never_rejects_and_never_lowers_a_score():
    text = BODY + " You must be authorized to work without visa sponsorship."
    said, unsaid = score("Cost Engineer", text, "Austin, TX", None), score("Cost Engineer", BODY, "Austin, TX", None)
    assert not said.rejected and said.total == unsaid.total and said.status == unsaid.status
    assert "NO_SPONSORSHIP_STATED" in said.flags  # shown to the owner, nothing more
    assert score("Cost Engineer", text, "Istanbul", None).status == "SHORTLISTED"


def test_location_order():
    where = ["Kadıköy, Istanbul", "Levent, Istanbul", "Berlin, Germany", "Austin, TX"]
    points = [score("Cost Engineer", BODY, w, None).dims["location"] for w in where]
    assert points == sorted(points, reverse=True) and len(set(points)) == 4


def test_unknown_place_or_language_needs_review():
    assert score("Cost Engineer", BODY, "", None).status == "REVIEW_REQUIRED"
    assert score("Cost Engineer", BODY + " Fluent German is required.", "Istanbul", None).status == "REVIEW_REQUIRED"


def test_commercial_title_outside_construction_is_out():
    text = "Grow our mobile game revenue with brand partners and influencers. " * 10
    assert "OUT_OF_DOMAIN" in score("Commercial Manager", text, "Istanbul", None).rejected


def test_american_job_without_a_sponsorship_path_is_only_marked():
    s = score("Project Controls Manager", BODY, "Austin, TX", "hybrid")
    assert "NO_SPONSORSHIP_STATED" in s.flags and s.status == "SHORTLISTED"
    s = score("Project Controls Manager", BODY + " Visa sponsorship is available.", "Austin, TX", "hybrid")
    assert "NO_SPONSORSHIP_STATED" not in s.flags
    assert "NO_SPONSORSHIP_STATED" not in score("Project Controls Manager", BODY, "Frankfurt, Germany", None).flags


def test_remote_in_an_unknown_country_is_not_open_remote():
    assert "UNKNOWN_LOCATION" in score("Cost Engineer", BODY, "Philippines", "remote").flags
    assert "UNKNOWN_LOCATION" not in score("Cost Engineer", BODY, "Remote - Worldwide", "remote").flags
    assert score("Cost Engineer", BODY, "Turkey", "remote").status == "SHORTLISTED"


@pytest.mark.parametrize(
    ("area", "place", "workplace", "inside"),
    [
        ("ISTANBUL", "Istanbul", None, True),
        ("ISTANBUL", "İSTANBUL / Türkiye", None, True),
        ("ISTANBUL", "Avcılar, Türkiye", None, True),
        ("ISTANBUL", "Türkiye", None, True),
        ("ISTANBUL", "Ankara / Istanbul", None, True),
        ("ISTANBUL", "Ankara, Türkiye", None, False),
        ("ISTANBUL", "İzmir", None, False),
        ("ISTANBUL", "London, UK", None, False),
        ("ISTANBUL", "Remote - Worldwide", "remote", False),
        ("ISTANBUL,REMOTE", "Remote - Worldwide", "remote", True),
        ("TR", "Ankara, Türkiye", None, True),
        ("istanbul, uk", "London, UK", None, True),
        ("ALL", "Philippines", None, True),
        ("", "Berlin, Germany", None, True),  # empty: the profile's own setting, ALL in the example
    ],
)
def test_search_area(monkeypatch, area, place, workplace, inside):
    monkeypatch.setenv("SEARCH_AREAS", area)
    assert ("OUTSIDE_SEARCH_AREA" not in score("Cost Engineer", BODY, place, workplace).rejected) is inside


def test_search_area_is_part_of_the_rules_version(monkeypatch):
    monkeypatch.setenv("SEARCH_AREAS", "TR")
    first = version()
    monkeypatch.setenv("SEARCH_AREAS", "UK,TR")
    assert first != version()
    monkeypatch.setenv("SEARCH_AREAS", "ISTANBULL")
    with pytest.raises(ValueError, match="SEARCH_AREAS_UNKNOWN_NAME"):
        version()


def test_a_degree_in_another_field_waits_for_a_person():
    text = "Project planning and stakeholder reporting for industrial energy systems and commissioning. " * 6
    need = "Bachelor's degree in mechanical engineering, electrical engineering or a related field."
    assert "OTHER_DISCIPLINE" in score("Project Manager", text + need, "Istanbul", None).flags
    assert score("Project Manager", text + need, "Istanbul", None).status != "SHORTLISTED"
    also = need.replace("electrical", "civil")
    assert "OTHER_DISCIPLINE" not in score("Project Manager", text + also, "Istanbul", None).flags


def test_preferred_qualifications_do_not_block_mandatory_ones_do():
    pref = " Fluent German is a plus. PMP preferred. Mechanical engineering degree is desirable."
    s_pref = score("Project Controls Manager", BODY + pref, "Istanbul, Türkiye", "hybrid")
    assert s_pref.status == "SHORTLISTED"
    assert not ({"LANGUAGE_REQUIREMENT", "LICENCE_REQUIRED", "OTHER_DISCIPLINE"} & set(s_pref.flags))

    req = " Fluent German is required. PMP is mandatory."
    s_req = score("Project Controls Manager", BODY + req, "Istanbul, Türkiye", "hybrid")
    assert s_req.status == "REVIEW_REQUIRED"
    assert {"LANGUAGE_REQUIREMENT", "LICENCE_REQUIRED"} <= set(s_req.flags)


def test_work_authorization_meaning_and_country_context():
    willing = lambda _country=None: "No, willing to relocate and obtain work permit"  # noqa: E731
    authorized_eu = lambda c=None: "Yes, EU citizen" if c == "EU" else "No, requires sponsorship"  # noqa: E731

    # EU job without explicit no-sponsorship: willing candidate is not stuck in WORK_AUTHORIZATION_UNCLEAR
    eu_open = score("Project Controls Manager", BODY, "Frankfurt, Germany", "hybrid", authorization=willing)
    assert "WORK_AUTHORIZATION_QUESTION" in eu_open.flags
    assert "WORK_AUTHORIZATION_UNCLEAR" not in eu_open.flags
    assert eu_open.status == "SHORTLISTED"

    # EU job explicitly forbidding sponsorship: marked, not rejected
    eu_closed = score(
        "Project Controls Manager",
        BODY + " Must already hold authorization to work without visa sponsorship.",
        "Frankfurt, Germany",
        "hybrid",
        authorization=willing,
    )
    assert not eu_closed.rejected and eu_closed.status == "SHORTLISTED"

    # Candidate already authorized in EU is NOT rejected by no-sponsorship clause in EU
    eu_ok = score(
        "Project Controls Manager",
        BODY + " Must already hold authorization to work without visa sponsorship.",
        "Frankfurt, Germany",
        "hybrid",
        authorization=authorized_eu,
    )
    assert "NO_WORK_AUTHORIZATION_PATH" not in eu_ok.rejected
    assert eu_ok.status == "SHORTLISTED"

    # North America without stated sponsorship is marked for the owner and stays on the list
    na_unsp = score("Project Controls Manager", BODY, "Austin, TX", "hybrid", authorization=willing)
    assert "NO_SPONSORSHIP_STATED" in na_unsp.flags
    assert na_unsp.status == "SHORTLISTED"


def test_seniority_mention_does_not_force_manual_review_for_strong_target_fit():
    text = BODY.replace("5+ years", "10+ years")
    s = score("Project Controls Manager", text, "Istanbul, Türkiye", "hybrid")
    assert "SENIORITY_UNCLEAR" in s.flags
    assert s.status == "SHORTLISTED"


def test_salary_floor_screening_respects_country_basis_and_period():
    # Synthetic example floors only (never candidate data).
    floors = lambda c=None: "Minimum 2000 USD/month net" if c == "TR" else "Minimum 3500 USD/month net"  # noqa: E731

    # Unstated salary is never rejected.
    assert score("Project Controls Manager", BODY, "Istanbul, Türkiye", "hybrid", salary=floors).status == "SHORTLISTED"

    # Upper bound strictly below TR monthly net floor -> rejected.
    low_tr = BODY + " Compensation: 1,200 - 1,800 USD per month net."
    assert (
        "BELOW_SALARY_FLOOR"
        in score("Project Controls Manager", low_tr, "Istanbul, Türkiye", "hybrid", salary=floors).rejected
    )

    # Same range in gross (basis mismatch) is NOT rejected because net != gross.
    gross_tr = BODY + " Compensation: 1,200 - 1,800 USD per month gross."
    assert (
        "BELOW_SALARY_FLOOR"
        not in score("Project Controls Manager", gross_tr, "Istanbul, Türkiye", "hybrid", salary=floors).rejected
    )

    # Upper bound meeting TR floor but below international floor: accepted in TR, rejected abroad.
    mid_range = BODY + " Compensation: 2,200 - 2,800 USD/month net."
    assert (
        "BELOW_SALARY_FLOOR"
        not in score("Project Controls Manager", mid_range, "Istanbul, Türkiye", "hybrid", salary=floors).rejected
    )
    assert (
        "BELOW_SALARY_FLOOR"
        in score("Project Controls Manager", mid_range, "Berlin, Germany", "hybrid", salary=floors).rejected
    )

    # Annual net salary converted properly (36,000 USD/year net = 3,000/mo < 3,500/mo international floor).
    annual_low = BODY + " Salary: 30,000 - 36,000 USD/year net."
    assert (
        "BELOW_SALARY_FLOOR"
        in score("Project Controls Manager", annual_low, "Berlin, Germany", "hybrid", salary=floors).rejected
    )
    annual_ok = BODY + " Salary: 42,000 - 54,000 USD/year net."
    assert (
        "BELOW_SALARY_FLOOR"
        not in score("Project Controls Manager", annual_ok, "Berlin, Germany", "hybrid", salary=floors).rejected
    )


def test_fx_cross_currency_salary_screening():
    from aky_job_engine.pipelines.channels import FxSnapshot

    fx = FxSnapshot(
        base="USD", date="2027-01-01", source="ECB/frankfurter.app", rates={"USD": 1.0, "EUR": 0.9, "TRY": 35.0}
    )
    floors = lambda c=None: "Minimum 2000 USD/month net" if c == "TR" else "Minimum 3500 USD/month net"  # noqa: E731

    # 2,700 EUR/mo net = 3,000 USD/mo net < 3,500 USD/mo international floor -> rejected with FX.
    eu_low = BODY + " Salary: 2,200 - 2,700 EUR per month net."
    assert (
        "BELOW_SALARY_FLOOR"
        not in score("Project Controls Manager", eu_low, "Berlin, Germany", "hybrid", salary=floors).rejected
    )
    assert (
        "BELOW_SALARY_FLOOR"
        in score("Project Controls Manager", eu_low, "Berlin, Germany", "hybrid", salary=floors, fx=fx).rejected
    )

    # Gross EUR is NEVER compared against a net USD floor even with FX.
    eu_gross = BODY + " Salary: 2,200 - 2,700 EUR per month gross."
    assert (
        "BELOW_SALARY_FLOOR"
        not in score("Project Controls Manager", eu_gross, "Berlin, Germany", "hybrid", salary=floors, fx=fx).rejected
    )

    # 52,500 TRY/mo net = 1,500 USD/mo net < 2,000 USD/mo TR floor -> rejected; 87,500 TRY = 2,500 USD -> passes.
    tr_low = BODY + " Aylık net ücret: 45.000 - 52.500 TL."
    tr_ok = BODY + " Aylık net ücret: 75.000 - 87.500 TL."
    assert (
        "BELOW_SALARY_FLOOR"
        in score("Project Controls Manager", tr_low, "Istanbul, Türkiye", "hybrid", salary=floors, fx=fx).rejected
    )
    assert (
        "BELOW_SALARY_FLOOR"
        not in score("Project Controls Manager", tr_ok, "Istanbul, Türkiye", "hybrid", salary=floors, fx=fx).rejected
    )


def test_competitive_salary_expectation_range_and_floor():
    from aky_job_engine.pipelines.channels import FxSnapshot, competitive_salary_expectation

    fx = FxSnapshot(base="USD", date="2027-01-01", source="ECB/frankfurter.app", rates={"USD": 1.0, "EUR": 0.9})
    # Synthetic example floor only.
    floor = "Minimum 2500 USD/month net"

    # 4,000 - 6,000 EUR/month gross -> upper 6,000 - 7.5% of 2,000 (150) = 5,850 EUR/month gross.
    res = competitive_salary_expectation("Compensation: 4,000 - 6,000 EUR per month gross.", floor, fx=fx)
    assert res is not None
    assert res["target"] == 5850
    assert res["formatted"] == "5,850 EUR / monthly (gross)"

    # Annual range rounds cleanly to nearest 500.
    ann = competitive_salary_expectation("Salary: 60,000 - 80,000 EUR per year gross.", floor, fx=fx)
    assert ann is not None
    assert ann["target"] == 78500
    assert ann["formatted"] == "78,500 EUR / annual (gross)"

    # Comparable net range strictly below floor returns None.
    assert competitive_salary_expectation("Salary: 1,500 - 2,000 USD per month net.", floor, fx=fx) is None

    # Single salary (no range) or unstated salary returns None.
    assert competitive_salary_expectation("Salary: 5,000 EUR per month gross.", floor, fx=fx) is None
    assert competitive_salary_expectation("Competitive compensation package.", floor, fx=fx) is None


def test_a_quantity_title_with_commercial_duties_is_judged_by_the_duties():
    body = BODY + " You lead contract administration, claims and variations, tender and bid reviews for the client."
    got = score("Senior Quantity Surveyor", body, "Istanbul", None)
    assert "TITLE_JUDGED_BY_DUTIES" in got.flags and not got.rejected
    assert score(
        "Quantity Surveyor", body + " Quantity take-offs and bills of quantities, take-offs daily.", "Istanbul", None
    ).rejected


def test_a_missing_text_is_neither_a_high_match_nor_a_rejection():
    got = score("Project Manager", "", "Berlin, Germany", None)
    assert got.status == "REVIEW_REQUIRED" and got.total <= 70
