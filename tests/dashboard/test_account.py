"""The owner's account, and the check that runs against the hosted project, here against its stand-in."""

import http.client as http_client
import json
import re

import httpx
import pytest
from conftest import EMAIL, KEY, SERVICE_KEY, handler, serve

from aky_job_engine import database as db
from aky_job_engine.pipelines import dashboard
from aky_job_engine.settings import Settings

PAGE = "https://example.github.io/engine/"


class Mailbox:
    def __init__(self):
        self.sent = []

    def send(self, *a):
        self.sent.append(a)


@pytest.fixture
def side(project, monkeypatch):
    """(settings, connection, HTTP side) of the invented project, with the owner's published page."""
    server, address = serve(handler(project))
    monkeypatch.setenv("SUPABASE_URL", address)
    s = Settings(database_url=project.url, storage_credential=SERVICE_KEY, candidate_email=EMAIL.upper())
    page = {"status": 200}

    def route(request: httpx.Request) -> httpx.Response:
        if request.url.host == "example.github.io":
            return httpx.Response(page["status"])
        c = http_client.HTTPConnection(
            request.url.host, request.url.port
        )  # the suite forbids httpx to leave the process
        c.request(request.method, request.url.raw_path.decode(), request.content, dict(request.headers))
        r = c.getresponse()
        return httpx.Response(r.status, content=r.read(), headers=dict(r.getheaders()))

    http = dashboard.Project(s, KEY, httpx.Client(transport=httpx.MockTransport(route)))
    http.page = page
    with db.connect(s) as conn:
        yield s, conn, http
    server.shutdown()


def test_first_invitation_makes_the_one_account(side, project):
    s, conn, http = side
    with project.admin() as c:
        c.execute("delete from aky.dashboard_users")
        c.execute("delete from auth.users")
    box = Mailbox()
    out = dashboard.invite(conn, s, http, box, "Example/engine")
    assert out == {"account": "MADE", "link": "MAILED_TO_OWNER"}
    to, _, text, _ = box.sent[0]
    code = re.search(re.escape(PAGE) + r"#davet=([0-9a-f]{56})\n", text)[1]
    assert to == EMAIL and project.codes[code] == EMAIL
    assert project.view("overview", project.tokens[project.session()["access_token"]])["jobs"]
    # A forgotten password, also after a revocation: same account, new link.
    assert dashboard.revoke(conn) == {"revoked": 1}
    assert dashboard.invite(conn, s, http, box, "example/engine")["account"] == "KEPT" and len(box.sent) == 2
    assert project.view("overview", project.tokens[project.session()["access_token"]])["jobs"]
    with project.admin() as c:
        assert c.execute("select count(*) as n from auth.users").fetchone()["n"] == 1
        kept = json.dumps(c.execute("select * from aky.audit_log").fetchall(), default=str)
    assert EMAIL not in kept and code not in kept


def test_no_invitation_to_a_page_that_is_not_there(side):
    s, conn, http = side
    http.page["status"] = 404
    box = Mailbox()
    with pytest.raises(dashboard.DashboardError, match="PAGE_NOT_PUBLISHED"):
        dashboard.invite(conn, s, http, box, "example/engine")
    assert box.sent == []


def test_the_check_passes_and_leaves_nothing(side, project):
    _, conn, http = side
    out = dashboard.check(conn, http)
    assert out["failed"] == [] and out["other_accounts"] == 0
    assert {"cv_link", "profile_link_refused", "backups_link_refused", "signup_refused", "revoked_refused", "signed_out_refused",
            "anonymous_owner_refused", "owner_list", "unconfirmed_action_refused", "confirmed_action", "confirmed_action_took_effect", "same_request_done_once", "revoked_owner_refused"} <= set(out)  # fmt: skip
    assert "@" not in json.dumps(out)
    with project.admin() as c:
        assert c.execute("select count(*) as n from auth.users").fetchone()["n"] == 1
        assert c.execute("select count(*) as n from aky.dashboard_users").fetchone()["n"] == 1
        assert c.execute("select count(*) as n from aky.owner_actions").fetchone()["n"] == 0
        left = "select count(*) as n from aky.platform_health_worlds where platform like 'company:panel-check%'"
        assert c.execute(left).fetchone()["n"] == 0


def test_the_check_notices_an_open_door(side, project):
    _, conn, http = side
    with project.admin() as c:
        c.execute("alter table auth.users disable trigger aky_only_invited")
        c.execute("grant execute on function public.aky_dashboard to anon")
        c.execute("create policy oops on storage.objects for select to authenticated using (true)")
        c.execute("update storage.buckets set public = true")
    out = dashboard.check(conn, http)
    assert set(out["failed"]) == {"signup_lock", "bucket_private", "profile_link_refused", "backups_link_refused"}
