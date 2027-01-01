"""Assisted applications: only the owner, drafts before, one mail only after a confirmed application and an approval."""

import base64
import dataclasses
import json
import uuid

import psycopg
import pytest

from aky_job_engine import database as db
from aky_job_engine.pipelines import assisted, company_site, outreach
from aky_job_engine.settings import Settings

DENIED = psycopg.errors.InsufficientPrivilege
PAGE = "https://ornek.example/kariyer"


class Box:
    def __init__(self):
        self.sent = []

    def send(self, to, subject, body, key, thread_id=None, files=()):
        self.sent.append((to, subject, body))
        return f"<{len(self.sent)}@test>"

    def thread_of(self, message_id):
        return "1"


def call(p, claims, method, path, body=None, role="authenticated"):
    sql = "select public.aky_assistant(%s, %s, %s) as r"
    return p.ask(sql, (method, path, json.dumps(body or {})), claims, role=role)[0]["r"]


def act(p, claims, action, args):
    sql = "select public.aky_owner(%s, %s, %s) as r"
    return p.ask(sql, (action, json.dumps(args | {"confirm": True}), uuid.uuid4()), claims)[0]["r"]


@pytest.fixture
def world(project, monkeypatch):
    s = Settings(database_url=project.url, data_key=base64.b64encode(b"k" * 32).decode())
    monkeypatch.setattr(
        company_site,
        "look",
        lambda *_: company_site.Site("ornek.example", ["ik@ornek.example"], [], {"ik@ornek.example": PAGE}),
    )
    monkeypatch.setattr(outreach, "_attachments", lambda *a: ())
    with db.connect(s) as conn:
        conn.execute("update job_scores set total_score = 92")
        conn.commit()
        assert assisted.prepare(conn, s)["with_contact"] >= 2
        yield project, conn, s


def jobs(p, me):
    return call(p, me, "GET", "/v4/assistant/jobs", {"limit": 50})["body"]


def test_only_the_owner(world):
    p, _, _ = world
    for claims, role in ((None, "anon"), (p.claims(p.stranger()), "authenticated")):
        with pytest.raises(DENIED):
            call(p, claims, "GET", "/v4/assistant/jobs", role=role)


def test_the_extension_gets_the_job_its_documents_and_the_draft(world):
    p, _, _ = world
    me = p.claims()
    ready = [x for x in jobs(p, me)["items"] if x["preparation_status"] == "READY" and x["contacts_ready"]]
    job = ready[0]["job_id"]
    base = f"/v4/assistant/jobs/{job}"
    assert call(p, me, "GET", base)["body"]["description"]
    assert call(p, me, "GET", base + "/documents")["body"]["documents"][0]["path"].startswith("jobs/")
    got = call(p, me, "GET", base + "/answers")["body"]
    assert "answers" in got and got["profile"]["full_name"]
    assert call(p, me, "GET", base + "/contacts")["body"]["contacts"][0]["email"] == "ik@ornek.example"
    draft = call(p, me, "GET", base + "/drafts")["body"]["drafts"][0]
    assert draft["body"] != draft["body_after_application"]
    assert call(p, me, "POST", base + "/prepare")["body"]["state"] == "READY"
    url = ready[0]["source_url"]
    assert call(p, me, "POST", "/v4/assistant/intake", {"url": url, "title": "Planner", "employer": "Demo"})[
        "body"
    ] == {"state": "KNOWN", "job_id": job}
    new = {"url": "https://jobs.example.com/1", "title": "Planning Lead", "employer": "Demo", "source": "linkedin"}
    assert call(p, me, "POST", "/v4/assistant/intake", new)["status"] == 202
    assert call(p, me, "POST", "/v4/assistant/intake", new)["status"] == 202
    assert call(p, me, "GET", "/v4/assistant/nothing")["status"] == 404


def test_one_mail_only_after_a_confirmed_application_and_the_approval(world):
    p, conn, s = world
    me = p.claims()
    first, second = [x["job_id"] for x in jobs(p, me)["items"] if x["contacts_ready"]][:2]
    box = Box()

    def report(job, result, **more):
        return call(
            p,
            me,
            "POST",
            f"/v4/assistant/jobs/{job}/application-result",
            {"result": result, "platform": "linkedin"} | more,
        )

    def run():
        out = assisted.send(conn, s, mail=box)
        conn.commit()
        return out

    assert report(first, "RECEIPT_CONFIRMED")["status"] == 422
    assert report(first, "SUBMITTED_UNVERIFIED")["body"] == {
        "application_status": "SUBMITTED_UNVERIFIED",
        "followup": "NONE",
    }
    assert report(second, "SKIPPED")["body"]["application_status"] == "SKIPPED"
    assert run()["sent"] == 0 and not box.sent
    assert report(first, "USER_CONFIRMED")["body"] == {
        "application_status": "APPLIED_CONFIRMED",
        "followup": "NEEDS_APPROVAL",
    }
    assert run()["sent"] == 0 and not box.sent
    with pytest.raises(psycopg.errors.RaiseException, match="APPROVAL_STATEMENT_REQUIRED"):
        act(p, me, "approve_followup", {})
    assert (
        act(p, me, "approve_followup", {"statement": "I APPROVE MAIL AFTER APPLICATION"})["state"]
        == "FOLLOWUP_APPROVED"
    )
    assert run()["sent"] == 1 and box.sent[0][0] == "ik@ornek.example"
    assert run()["sent"] == 0
    assert report(first, "USER_CONFIRMED")["body"]["followup"] == "SENT"
    assert report(first, "SKIPPED")["status"] == 409
    assert run()["sent"] == 0 and len(box.sent) == 1
    row = conn.execute("select state, gmail_message_id from outreach where not dry_run").fetchall()
    assert [(r["state"], r["gmail_message_id"]) for r in row] == [("OUTREACH_SENT", "<1@test>")]
    assert jobs(p, me)["counts"]["mailed"] == 1


def test_stop_and_forced_simulation_hold_the_mail(world, monkeypatch):
    p, conn, s = world
    me = p.claims()
    job = next(x["job_id"] for x in jobs(p, me)["items"] if x["contacts_ready"])
    act(p, me, "approve_followup", {"statement": "I APPROVE MAIL AFTER APPLICATION"})
    call(p, me, "POST", f"/v4/assistant/jobs/{job}/application-result", {"result": "USER_CONFIRMED"})
    box = Box()
    monkeypatch.setenv("DRY_RUN", "true")
    assert assisted.send(conn, s, mail=box)["sent"] == 0
    monkeypatch.delenv("DRY_RUN")
    assert assisted.send(conn, dataclasses.replace(s, kill_switch=True), mail=box)["sent"] == 0
    act(p, me, "stop", {})
    assert assisted.send(conn, s, mail=box)["sent"] == 0 and not box.sent
