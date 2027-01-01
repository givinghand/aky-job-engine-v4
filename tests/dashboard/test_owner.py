"""The intervention steps: only the invited owner, only with a confirmation, once, and written down."""

import json
import uuid

import psycopg
import pytest
from test_panel import PHONE, ready, sign_in, tab  # noqa: F401 - fixture

DENIED = psycopg.errors.InsufficientPrivilege
REFUSED = psycopg.errors.RaiseException


def act(p, claims, action, args=None, request=None, role="authenticated"):
    sql = "select public.aky_owner(%s, %s, %s) as r"
    return p.ask(sql, (action, json.dumps(args or {}), request), claims, role=role)[0]["r"]


def wall(p, status="AUTH_REQUIRED"):
    with p.admin() as c:
        c.execute("set search_path = aky")
        c.execute("select platform_report('linkedin', %s, 'agent:test')", (status,))


def status_of(p, platform="linkedin"):
    with p.admin() as c:
        return c.execute("select status from aky.platform_health where platform = %s", (platform,)).fetchone()["status"]


def question(p):
    with p.admin() as c:
        return c.execute("""insert into aky.form_questions (application_id, question)
            select id, 'Do you hold a site safety card?' from aky.applications where dry_run order by id limit 1 returning id, application_id""").fetchone()  # fmt: skip


def test_nobody_but_the_owner(project):
    wall(project)
    other = project.claims(project.stranger())
    me = project.claims()
    args = {"platform": "linkedin", "confirm": True}
    for claims, role in ((None, "anon"), (other, "authenticated"), ({**me, "session_id": me["sub"]}, "authenticated")):
        for action in ("list", "platform_ready"):
            with pytest.raises(DENIED):
                act(project, claims, action, args, uuid.uuid4(), role=role)
    with project.admin() as c:
        c.execute("update aky.dashboard_users set revoked_at = now()")
    with pytest.raises(DENIED):
        act(project, me, "platform_ready", args, uuid.uuid4())
    assert status_of(project) == "AUTH_REQUIRED"


def test_a_confirmation_a_request_id_and_only_the_named_steps(project):
    wall(project)
    me = project.claims()
    for args, request, code in (
        ({"platform": "linkedin"}, uuid.uuid4(), "CONFIRMATION_REQUIRED"),
        ({"platform": "linkedin", "confirm": True}, None, "REQUEST_ID_REQUIRED"),
    ):
        with pytest.raises(REFUSED, match=code):
            act(project, me, "platform_ready", args, request)
    for action in ("delete", "motor_on", "set_mode"):
        with pytest.raises(REFUSED, match="UNKNOWN_ACTION"):
            act(project, me, action, {"confirm": True}, uuid.uuid4())
    for f in ("owner_write('platform_ready', '{}')", "owner_list()"):  # no way past the door
        with pytest.raises(DENIED):
            project.ask(f"select aky.{f}", claims=me)
    assert status_of(project) == "AUTH_REQUIRED"


def test_a_step_is_done_once_and_written_down(project):
    wall(project)
    me, request, args = project.claims(), uuid.uuid4(), {"platform": "linkedin", "confirm": True}
    assert act(project, me, "platform_ready", args, request) == {"state": "HEALTHY"}
    wall(project, "CAPTCHA_REQUIRED")
    assert act(project, me, "platform_ready", args, request) == {"state": "HEALTHY"}  # the stored answer
    assert status_of(project) == "CAPTCHA_REQUIRED"  # and nothing happened a second time
    with pytest.raises(REFUSED, match="REQUEST_ID_REUSED"):
        act(project, me, "platform_ready", {"platform": "indeed", "confirm": True}, request)
    with project.admin() as c:
        assert c.execute("select count(*) as n from aky.owner_actions").fetchone()["n"] == 1
        assert c.execute("select count(*) as n from aky.audit_log where event_code = 'OWNER_PLATFORM_READY'").fetchone()["n"] == 1  # fmt: skip


def test_an_answer_and_an_unclear_result(project):
    me = project.claims()
    q = question(project)
    listed = act(project, me, "list")
    assert [x["id"] for x in listed["questions"]] == [q["id"]]
    assert act(project, me, "answer_question", {"id": q["id"], "answer": "Yes", "confirm": True}, uuid.uuid4()) == {"state": "QUEUED_AGAIN"}  # fmt: skip
    with pytest.raises(REFUSED, match="ALREADY_ANSWERED"):
        act(project, me, "answer_question", {"id": q["id"], "answer": "No", "confirm": True}, uuid.uuid4())
    with project.admin() as c:
        c.execute("""insert into aky.submissions (opportunity_id, platform, target_key, target_url, dry_run, state)
            select min(id), 'linkedin', 'linkedin:1', 'https://www.linkedin.com/jobs/view/1', true, 'RECONCILIATION_REQUIRED' from aky.job_postings""")  # fmt: skip
    sid = act(project, me, "list")["uncertain"][0]["submission_id"]
    with pytest.raises(REFUSED, match="BAD_RECEIPT"):  # a real receipt cannot be filed on a simulation
        act(project, me, "reconcile", {"id": sid, "verdict": "SENT", "receipt": "R-77", "confirm": True}, uuid.uuid4())
    assert act(project, me, "reconcile", {"id": sid, "verdict": "SENT", "receipt": "SIM-77", "confirm": True}, uuid.uuid4()) == {"state": "CONFIRMED"}  # fmt: skip
    assert act(project, me, "list")["uncertain"] == []


def test_the_owner_on_a_phone(project, panel, tab):  # noqa: F811
    wall(project)
    question(project)
    url, page = panel(project), tab(viewport=PHONE)
    sign_in(page, url)
    ready(page)
    page.goto(f"{url}#/mudahale")
    page.get_by_text("Do you hold a site safety card?").first.wait_for()
    page.on("dialog", lambda d: d.accept())
    page.get_by_role("button", name="Müdahaleyi tamamladım").click()
    page.get_by_text("Müdahale bekleyen platform yok.").wait_for()
    assert status_of(project) == "HEALTHY"
    page.get_by_label("Cevabın", exact=True).fill("Yes")
    page.get_by_role("button", name="Cevabı kaydet").click()
    page.get_by_text("Cevap bekleyen soru yok.").wait_for()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_the_owner_alone_switches_live_on_the_panel(project):
    me, other = project.claims(), project.claims(project.stranger())
    args = {"statement": "I APPROVE LIVE SENDING", "confirm": True}
    for claims, role in ((None, "anon"), (other, "authenticated")):
        with pytest.raises(DENIED):
            act(project, claims, "go_live", args, uuid.uuid4(), role=role)
    with pytest.raises(REFUSED, match="CONFIRMATION_REQUIRED"):
        act(project, me, "go_live", {"statement": args["statement"]}, uuid.uuid4())
    assert act(project, me, "list")["operations"]["live"] is False
    assert act(project, me, "go_live", args, uuid.uuid4()) == {"state": "LIVE_APPROVED"}
    listed = act(project, me, "list")
    assert listed["operations"]["live"] is True and listed["mode"] == "LIVE"
