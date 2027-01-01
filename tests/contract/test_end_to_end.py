"""The whole chain on the real Edge Function in DRY_RUN: intake, score, V18 pack, delivery, synthetic application, result,
panel. Every application here goes to the synthetic form on this machine; none of it is a portal application."""

from __future__ import annotations

import json

from test_bridge_http import server  # noqa: F401 - fixture
from test_platform import item

from aky_job_engine import database as db
from aky_job_engine.adapters.todoist import FakeTasks
from aky_job_engine.pipelines import classify, intake, manual, submit, tailor
from operators.core import platform
from operators.core.batch import BatchOperator
from operators.core.bridge_client import OperatorBridgeClient
from operators.core.channel import apply_on_channel
from operators.core.config import OperatorConfig
from operators.core.form_portal import FormPortalSubmitter
from operators.core.synthetic_portal import SyntheticPortalServer

LINKEDIN = "https://www.linkedin.com/jobs/view/4012345678"
KARIYER = "https://www.kariyer.net/is-ilani/ornek-proje-kontrol-3987654"
INDEED = "https://tr.indeed.com/viewjob?jk=abc123def"


def client(call, conn):
    secret = db.scalar(conn, "select create_service('cloud')")
    conn.commit()
    return OperatorBridgeClient(
        OperatorConfig(call.url, operator_id="cloud", service_secret=secret, allow_insecure_loopback=True)
    )


def run(bridge, faults=None, questions=None, wrap=lambda s: s):
    with SyntheticPortalServer() as portal:
        portal.state.faults.update(faults or {})
        portal.state.questions.update(questions or {})
        return BatchOperator(bridge, wrap(FormPortalSubmitter(portal.base_url))).run()


def on_channel(bridge, job, url, wrap=lambda s: s):
    with SyntheticPortalServer() as portal:
        return apply_on_channel(bridge, wrap(FormPortalSubmitter(portal.base_url)), job_id=job["id"], target_url=url,
                                company=job["company"], title=job["title"])  # fmt: skip


def job_row(conn, job_id):
    return db.one(
        conn,
        """select j.id, j.title, j.apply_url, c.legal_name as company, a.id as application_id, a.state, a.channel, a.channel_reason
           from job_postings j join companies c on c.id = j.company_id join applications a on a.job_id = j.id and a.dry_run
           where j.id = %s""",
        (job_id,),
    )


def count(conn, sql, *args):
    return db.scalar(conn, sql, args)


def permitted(conn, job_id):
    """The synthetic world's permitted portal: config/application_channels.yaml lists none for real."""
    conn.execute("update applications set channel = 'BROWSER', channel_reason = 'TEST' where job_id = %s", (job_id,))
    conn.commit()


def test_from_intake_to_the_panel(server, conn, settings, tmp_path, allow_loopback_httpx):  # noqa: F811
    call, _, _ = server
    conn.execute("update applications set channel = 'MANUAL'")
    conn.commit()
    with client(call, conn) as bridge:
        # discovery and intake: two postings of the platform agent
        out = bridge.intake_batch(
            [
                item("e2e-1", source="company_site", url="https://alpha.example.com/jobs/1", employer="Alpha Yapi"),
                item("e2e-2", source="company_site", url="https://beta.example.com/jobs/2", employer="Beta Yapi", title="Cost Control Manager"),
            ],
            "e2e-intake-1",
        )  # fmt: skip
        assert [r["state"] for r in out["items"]] == ["ACCEPTED", "ACCEPTED"]
        intake.drain(conn)
        classify.run(conn)
        jobs = {i["external_id"]: i for i in bridge.flow()}
        a, b = jobs["e2e-1"]["job_id"], jobs["e2e-2"]["job_id"]
        assert {jobs[k]["decision"] for k in jobs} == {"SHORTLISTED"}
        # the CV request, the V18 packs, the delivery with hashes
        assert [r["result"] for r in bridge.request_documents([a, b])["items"]] == ["QUEUED", "QUEUED"]
        tailor.run(conn, settings)
        submit.hand_out(conn, settings)
        conn.commit()
        delivered = platform.deliver(bridge, [a, b], tmp_path / "packs")
        assert [p["files"] for p in delivered["packages"]] == [4, 4] and not delivered["failed"]
        manifest = json.loads(next((tmp_path / "packs").glob(f"job_{a}_r*/manifest.json")).read_text())
        assert manifest["master"] == "V18"
        permitted(conn, a)
        permitted(conn, b)

        # the session of alpha ends: beta goes on, one platform task, the job waits
        first = run(bridge, faults={str(a): "expired"})
        assert {j["job_id"]: j["outcome"] for j in first.jobs} == {a: "HANDOFF", b: "APPLIED_CONFIRMED"}
        assert job_row(conn, a)["channel_reason"] == "GATE_LOGIN_REQUIRED"
        assert count(conn, "select status from platform_health where platform = 'company:alpha.example.com'") == "AUTH_REQUIRED"  # fmt: skip
        again = run(bridge)
        assert again.jobs == [] and again.real_applications == 0
        held = on_channel(bridge, job_row(conn, a), "https://alpha.example.com/jobs/1")
        assert (held["outcome"], held["code"]) == ("REFUSED", "PLATFORM_AUTH_REQUIRED")

        # a second report changes nothing, and Todoist gets one task
        bridge.report_platform("company:alpha.example.com", "AUTH_REQUIRED")
        open_tasks = "select count(*) from manual_actions where reason = 'PLATFORM_SESSION' and resolved_at is null"
        assert count(conn, open_tasks) == 1
        tasks = FakeTasks()
        manual.sync(conn, settings, tasks)
        manual.sync(conn, settings, tasks)
        conn.commit()
        assert count(conn, "select count(*) from manual_actions where reason = 'PLATFORM_SESSION'") == 1

        # the owner says the session is back: the job goes into the queue again and is done
        assert count(conn, "select owner_write('platform_ready', '{\"platform\": \"company:alpha.example.com\"}')->>'state'") == "HEALTHY"  # fmt: skip
        conn.commit()
        assert job_row(conn, a)["channel"] == "BROWSER"
        after = run(bridge)
        assert [(j["job_id"], j["outcome"]) for j in after.jobs] == [(a, "APPLIED_CONFIRMED")], after

        # three more independent channels of one posting; the same real target never twice
        job = job_row(conn, a)
        for url in (LINKEDIN, KARIYER, INDEED):
            assert on_channel(bridge, job, url)["outcome"] == "CONFIRMED", url
        for url, code in (
            (LINKEDIN + "/?utm_source=x", "TARGET_ALREADY_USED"),
            (job["apply_url"], "TARGET_ALREADY_USED"),
        ):
            assert on_channel(bridge, job, url)["code"] == code
        assert count(conn, "select count(*) from submissions where opportunity_id = %s and state = 'CONFIRMED'", a) == 4

        # result and panel: simulated only
        operations = count(conn, "select panel_operations()")
        assert {x["world"] for x in operations["applications"]} == {"SIMULATED"}
        assert {x["platform"] for x in operations["applications"]} >= {"linkedin", "kariyer.net", "indeed", "company:alpha.example.com"}  # fmt: skip
        assert count(conn, "select count(*) from applications where not dry_run") == 0


class Lost:
    """The network ends after the button, or once before it."""

    def __init__(self, inner, after):
        self.inner, self.after, self.hiccups = inner, after, 1

    def submit(self, request):
        if self.after:
            request.before_submit()
        elif not self.hiccups:
            return self.inner.submit(request)
        self.hiccups = 0
        raise ConnectionError("gone")


def test_a_lost_connection_an_unclear_result_and_a_damaged_pack(server, conn, settings, allow_loopback_httpx):  # noqa: F811
    call, _, _ = server
    ids = [r["job_id"] for r in conn.execute("select job_id from applications where dry_run order by job_id limit 3")]
    conn.execute("update applications set channel = 'MANUAL'")
    conn.commit()
    first, a, b = ids
    with client(call, conn) as bridge:
        permitted(conn, first)  # a short hiccup before the button: tried again, sent once
        hiccup = run(bridge, wrap=lambda s: Lost(s, after=False))
        assert [j["outcome"] for j in hiccup.jobs] == ["RETRY_LATER", "APPLIED_CONFIRMED"], hiccup
        assert count(conn, "select count(*) from submissions") == 1
        conn.execute("update applications set channel = 'MANUAL'")
        permitted(conn, a)
        after = run(bridge, wrap=lambda s: Lost(s, after=True))
        assert [j["outcome"] for j in after.jobs] == ["UNCERTAIN"], after
        row = db.one(
            conn,
            "select id, state, application_id from submissions where application_id = %s",
            (job_row(conn, a)["application_id"],),
        )
        assert row["state"] == "RECONCILIATION_REQUIRED" and row["application_id"] == job_row(conn, a)["application_id"]
        assert run(bridge).jobs == []  # never sent again by itself
        assert on_channel(bridge, job_row(conn, a), job_row(conn, a)["apply_url"])["code"] == "TARGET_ALREADY_USED"
        # the owner looked and nothing went out
        verdict = json.dumps({"id": row["id"], "verdict": "NOT_SENT"})
        assert count(conn, "select owner_write('reconcile', %s::jsonb)->>'state'", verdict) == "NOT_SENT"
        conn.commit()
        assert [j["outcome"] for j in run(bridge).jobs] == ["APPLIED_CONFIRMED"]
        assert count(conn, "select state from submissions where application_id = %s and state = 'CONFIRMED'", job_row(conn, a)["application_id"])  # fmt: skip

        # a stored CV that no longer has its hash is never uploaded; a changed posting needs a new pack
        path = count(conn, """select f.path from cv_files f join applications p on p.cv_variant_id = f.variant_id
                              where p.job_id = %s and p.dry_run and f.kind = 'cv_pdf'""", b)  # fmt: skip
        file = settings.var_dir / "storage" / path
        good = file.read_bytes()
        file.write_bytes(good + b"changed")
        bad = on_channel(bridge, job_row(conn, b), LINKEDIN)
        assert (bad["outcome"], bad["code"]) == ("RELEASED", "SHA256_MISMATCH")
        assert (
            on_channel(bridge, job_row(conn, b), LINKEDIN)["code"] == "CV_FILES_MISSING"
        )  # marked, made again by the engine
        conn.execute("update job_postings set revision = revision + 1 where id = %s", (b,))
        conn.commit()
        assert on_channel(bridge, job_row(conn, b), KARIYER)["outcome"] == "REFUSED"
