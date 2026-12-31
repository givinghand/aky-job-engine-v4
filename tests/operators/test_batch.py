"""The batch operator on this machine: rehearsal, answers, walls, and the end of a machine."""

from __future__ import annotations

import json

import pytest

from operators import cli
from operators.core.answers import Question, match, plan
from operators.core.batch import BatchOperator
from operators.core.bridge_client import BridgeError
from operators.core.browser_portal import BrowserPortalSubmitter, BrowserUnavailable
from operators.core.config import OperatorMode
from operators.core.form_portal import FormPortalSubmitter
from operators.core.rehearsal import RehearsalBridge, rehearse
from operators.core.synthetic_portal import SyntheticPortalServer


@pytest.mark.parametrize("driver", ["form", "browser"])
def test_ten_applications_with_an_end_in_the_middle(driver, allow_loopback_httpx):
    try:
        out = rehearse(driver)
    except BrowserUnavailable as exc:
        pytest.skip(str(exc))
    assert out["result"] == "PASS", out
    assert out["simulated"] == {"applied_confirmed": 6, "handoff": 3, "uncertain": 1}
    assert out["pressed_twice"] == 0 and out["real_applications"] == 0


@pytest.mark.parametrize("stop_after", [0, 1, 9])
def test_the_place_of_the_stop_changes_nothing(stop_after, allow_loopback_httpx):
    assert rehearse("form", stop_after)["result"] == "PASS"


@pytest.mark.parametrize(
    ("label", "key"),
    [
        ("What is your salary expectation?", "salary_expectation"),
        ("Maaş beklentiniz nedir?", "salary_expectation"),
        ("Do you need visa sponsorship?", "visa_sponsorship_needed"),
        ("Current city", "current_location"),
        ("How many years of BIM experience do you have?", None),
        ("Do you agree to work in our salary bands?", None),
        ("Do you have a disability?", None),
        ("Askerlik durumunuz", None),
        ("Notice period and salary expectation", None),  # two answers in one field: a person decides
    ],
)
def test_a_question_finds_its_answer_or_a_person(label, key):
    assert match(label) == key


def test_only_an_approved_answer_is_filled_in():
    asked = (
        Question("Current city"),
        Question("Salary expectation"),
        Question("Hobbies", required=False),
        Question("Hobbies?"),
    )
    got = plan(asked, {"current_location": "APPROVED", "salary_expectation": "ASK_OWNER"})
    assert got.fill == {"Current city": "current_location"} and not got.complete
    assert got.ask == (
        {"question": "Salary expectation", "key": "salary_expectation"},
        {"question": "Hobbies?", "key": None},
    )


def test_live_is_not_possible():
    with pytest.raises(ValueError, match="DRY_RUN"):
        BatchOperator(RehearsalBridge(), FormPortalSubmitter("http://127.0.0.1:1"), mode=OperatorMode.LIVE)
    for driver in (FormPortalSubmitter, BrowserPortalSubmitter):
        with pytest.raises(ValueError, match="synthetic"):
            driver("https://careers.example.com")


def run(bridge, faults=None, **k):
    with SyntheticPortalServer() as portal:
        portal.state.faults.update(faults or {})
        report = BatchOperator(bridge, FormPortalSubmitter(portal.base_url), **k).run()
        return report, portal.state.submitted_jobs


def test_a_refusal_before_the_button_means_that_it_is_not_pressed(allow_loopback_httpx):
    bridge = RehearsalBridge(3)

    def refuse(*_a):
        raise BridgeError(403, "STOPPED")

    bridge.submitting = refuse
    report, sent = run(bridge)
    assert (report.state, report.code, report.left) == ("BLOCKED", "STOPPED", 3) and not sent


def test_the_portal_knows_the_application_already(allow_loopback_httpx):
    report, sent = run(RehearsalBridge(2), {"1": "duplicate"})
    assert [j["code"] for j in report.jobs] == ["ALREADY_APPLIED", ""] and len(sent) == 1


def test_a_wrong_file_is_never_uploaded(allow_loopback_httpx):
    bridge = RehearsalBridge(2)
    good, files = bridge.pdf, iter([bridge.pdf + b"x"])
    bridge.download_pack_file = lambda _f: next(files, good)
    report, sent = run(bridge)
    assert report.simulated["applied_confirmed"] == 2 and report.simulated["retry_later"] == 1 and len(sent) == 2


def test_time_is_up(allow_loopback_httpx):
    clock = iter(range(0, 100000, 600))
    report, _ = run(RehearsalBridge(10), clock=lambda: next(clock))
    assert (report.state, report.code) == ("PAUSED", "TIME_LIMIT") and report.left > 0


@pytest.mark.parametrize(("state", "code"), [("DONE", 0), ("PAUSED", 3), ("BLOCKED", 2), ("ERROR", 1)])
def test_every_end_has_its_exit_code_and_next_step(state, code):
    assert cli.EXIT[state] == code and cli.NEXT[state]


def test_the_standard_start_refuses_live_and_too_much(monkeypatch, capsys):
    monkeypatch.setenv("AKY_SERVICE_SECRET", "aky_" + "0" * 64)
    assert cli.main(["go", "--max-jobs", "51"]) != 0
    monkeypatch.setenv("AKY_MODE", "LIVE")
    assert cli.main(["go"]) != 0
    assert "aky_0" not in json.dumps(capsys.readouterr())
