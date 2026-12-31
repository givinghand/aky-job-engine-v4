"""Who can read what. The rights are those of the real migrations; the callers are the roles of a hosted project."""

import json

import psycopg
import pytest

from aky_job_engine import database as db
from aky_job_engine.settings import ROOT, Settings
from aky_job_engine.state.motors import MOTORS

VIEWS = ["overview", "jobs", "job", "companies", "company", "motors", "cvs", "inbox"]
DENIED = psycopg.errors.InsufficientPrivilege


def tables(p):
    with p.admin() as c:
        return [
            r["x"]
            for r in c.execute("select table_name as x from information_schema.tables where table_schema = 'aky'")
        ]


def test_anonymous_reads_nothing(project):
    for view in VIEWS:
        with pytest.raises(DENIED):
            project.ask("select public.aky_dashboard(%s)", (view,), role="anon")
    for t in tables(project):
        with pytest.raises(DENIED):
            project.ask(f"select * from aky.{t}", role="anon")
    assert project.ask("select * from storage.objects", role="anon") == []


def test_somebody_elses_account_reads_nothing(project):
    other = project.claims(project.stranger())
    for view in VIEWS:
        with pytest.raises(DENIED, match="NOT_ALLOWED"):
            project.view(view, other)
    assert project.ask("select * from storage.objects", claims=other) == []


def test_even_the_owner_has_no_direct_way_to_a_table(project):
    me = project.claims()
    for t in tables(project):
        with pytest.raises(DENIED):
            project.ask(f"select * from aky.{t}", claims=me)
    for f in ("panel_overview()", "panel_inbox()", "motor_status()", "issue_token('x-y', '{read}')"):
        with pytest.raises(DENIED):
            project.ask(f"select aky.{f}", claims=me)


def test_signed_out_revoked_or_forged_sessions_end(project):
    me = project.claims()
    assert project.view("overview", me)["jobs"]["total"]
    for wrong in ({**me, "role": "anon"}, {**me, "session_id": me["sub"]}, {k: v for k, v in me.items() if k != "session_id"}, {"role": "authenticated"}):  # fmt: skip
        with pytest.raises(DENIED):
            project.view("overview", wrong)
    with project.admin() as c:
        c.execute("delete from auth.sessions")
    with pytest.raises(DENIED):
        project.view("overview", me)
    me = project.claims()
    with project.admin() as c:
        c.execute("update aky.dashboard_users set revoked_at = now()")
    with pytest.raises(DENIED):
        project.view("overview", me)


def test_the_rows_themselves_are_closed_without_an_allowed_session(project):
    """The role behind the door has read rights, but its policies ask for the person again."""

    def seen(claims):
        with psycopg.connect(project.url) as c:
            c.execute("select set_config('request.jwt.claims', %s, true)", (json.dumps(claims),))
            c.execute("set local role aky_dashboard")
            return c.execute("select count(*) from aky.job_postings").fetchone()[0]

    assert seen(project.claims()) > 0
    assert seen({}) == seen(project.claims(project.stranger())) == 0


def test_the_door_can_only_read(project):
    with project.admin() as c:
        rights = c.execute("select distinct privilege_type as x from information_schema.role_table_grants where grantee = 'aky_dashboard'").fetchall()  # fmt: skip
        assert {r["x"] for r in rights} == {"SELECT"}
        f = c.execute("select p.provolatile::text as v, p.prosecdef as d, r.rolname as o from pg_proc p join pg_roles r on r.oid = p.proowner where p.proname = 'aky_dashboard'").fetchone()  # fmt: skip
        assert f == {"v": "s", "d": True, "o": "aky_dashboard"}
        hidden = {("contacts", "work_email_encrypted"), ("contacts", "email_hash"), ("outreach", "body_encrypted")}
        for t, column in hidden:
            assert not c.execute(f"select has_column_privilege('aky_dashboard', 'aky.{t}', '{column}', 'select') as x").fetchone()["x"]  # fmt: skip
        for t in ("api_tokens", "service_credentials", "suppressions", "approved_scope", "candidate_facts", "dashboard_users", "engines"):  # fmt: skip
            assert not c.execute(f"select has_table_privilege('aky_dashboard', 'aky.{t}', 'select') as x").fetchone()["x"]  # fmt: skip
        open_to = c.execute("select has_schema_privilege('aky_dashboard', 'public', 'create') as x").fetchone()["x"]
        assert not open_to


def test_nobody_else_can_open_an_account(project):
    with project.admin() as c:
        for email in ("new@example.invalid", "me@example.invalid", None):  # the invited address is used up, too
            with pytest.raises(psycopg.errors.RaiseException, match="SIGNUP_CLOSED"):
                c.execute("insert into auth.users (email) values (%s)", (email,))


def test_only_generated_cvs_can_be_opened(project):
    names = {r["name"] for r in project.ask("select bucket_id || '/' || name as name from storage.objects", claims=project.claims())}  # fmt: skip
    assert names and all(n.startswith("aky-private/jobs/") for n in names)
    with pytest.raises(DENIED):
        project.ask("insert into storage.objects (bucket_id, name) values ('aky-private', 'jobs/1/v1/x.pdf')", claims=project.claims())  # fmt: skip
    assert project.ask("delete from storage.objects returning name", claims=project.claims()) == []


def test_real_and_simulated_are_never_added_up(project):
    d = project.view("overview", project.claims())["worlds"]
    with project.admin() as c:
        simulated = c.execute("select count(*) as n from aky.applications where dry_run and state = 'APPLIED_CONFIRMED'").fetchone()["n"]  # fmt: skip
    assert simulated > 1 and d["SIMULATED"]["confirmed"] == simulated and d["REAL"]["confirmed"] == 1
    assert (d["REAL"]["unverified"], d["SIMULATED"]["unverified"]) == (1, 0)
    assert (d["REAL"]["mails"], d["SIMULATED"]["mails"]) == (0, 1) and d["REAL"]["actions"] == 1


def test_views_answer_from_the_tables(project):
    me = project.claims()
    with project.admin() as c:
        n = c.execute("select count(*) filter (where duplicate_of is null) as all, count(*) filter (where status = 'SHORTLISTED') as fit from aky.job_postings").fetchone()  # fmt: skip
        packs = c.execute("select count(*) as n from aky.cv_packs").fetchone()["n"]
    o = project.view("overview", me)
    assert (o["jobs"]["total"], o["jobs"]["fit"], o["cv"]["packs_made"]) == (n["all"], n["fit"], packs)
    assert sum(x["found"] for x in o["days"]) == n["all"] and len(o["days"]) == 14 and o["health"]["problems"] == ["SOURCE_FAILED"]  # fmt: skip
    motors = project.view("motors", me)["motors"]
    assert [m["motor"] for m in motors] == list(MOTORS)
    assert {m["motor"]: m["limit"] for m in motors} == {k: v.default for k, v in MOTORS.items()}
    assert all((m["workflow"] or "Antigravity") == MOTORS[m["motor"]].where for m in motors)
    by = {m["motor"]: m for m in motors}
    assert (by["discovery"]["last"]["items"], by["discovery"]["last"]["errors"]) == (120, 1)
    assert by["discovery"]["last"]["seconds"] == 40 and by["inbox"]["last_error"]["code"] == "GMAIL_NETWORK"
    companies = project.view("companies", me)
    assert len(companies["companies"]) == 4 and companies["sources"]
    assert project.view("company", me, id="EX-001")["name"] and project.view("company", me, id="nope") is None
    assert len(project.view("cvs", me)["packs"]) == packs and project.view("inbox", me)["answers"] == ["notice_period"]


def test_job_filters(project):
    me = project.claims()

    def hits(**a):
        return project.view("jobs", me, **a)

    every = hits()["total"]
    for wanted in ({"q": "demo epc"}, {"status": "SHORTLISTED"}, {"min": "90"}, {"source": "lever:demo"}, {"channel": "MANUAL"}, {"world": "REAL"}, {"application": "APPLIED_CONFIRMED"}):  # fmt: skip
        assert 0 < hits(**wanted)["total"] < every, wanted
    assert hits(q="%")["total"] == 0 and hits(q="'; drop table aky.motors; --")["total"] == 0
    assert hits(days="7")["total"] == every and hits(offset="1000")["rows"] == []
    one = project.view("job", me, id=hits(status="SHORTLISTED")["rows"][0]["id"])
    assert one["score"]["parts"]["role"] and one["packs"][0]["files"] and one["history"] and one["applications"]
    assert project.view("job", me, id=999999) is None
    with pytest.raises(psycopg.errors.InvalidParameterValue):
        project.view("secrets", me)


def test_views_answer_on_an_empty_database(empty_project):
    me = empty_project.claims()
    for view in VIEWS:
        empty_project.view(view, me, id="1")


def test_next_slot(project):
    with project.admin() as c:
        ask = "select aky.next_slot(%s, %s::timestamptz) as x"
        assert c.execute(ask, ("backup", "2026-12-31T19:00Z")).fetchone()["x"].isoformat()[:16] == "2027-01-03T00:31"
        same_day = c.execute(ask, ("process", "2026-12-31T09:23Z")).fetchone()["x"]
        assert same_day.astimezone(tz=None).timestamp() == c.execute("select '2026-12-31T14:23Z'::timestamptz as x").fetchone()["x"].timestamp()  # fmt: skip


def test_source_changes_are_kept(project):
    with project.admin() as c:
        c.execute("set search_path = aky")
        one = "insert into career_checks (catalog_id, page_status, reason) values ('EX-001', %s, %s) on conflict (catalog_id) do update set page_status = excluded.page_status, reason = excluded.reason, checked_at = now()"  # fmt: skip
        for state in (("OK", ""), ("OK", ""), ("ERROR", "PAGE_NOT_READABLE"), ("OK", "")):
            c.execute(one, state)
    d = project.view("company", project.claims(), id="EX-001")
    assert [h["status"] for h in d["history"]] == ["OK", "ERROR", "OK"] and d["errors"] == 1


def test_a_project_with_other_accounts_keeps_them_and_gets_no_lock(bare_project):
    url, c = bare_project
    c.execute("insert into auth.users (email) values ('app-user@example.invalid')")
    db.migrate(Settings(database_url=url))
    c.execute("insert into auth.users (email) values ('next@example.invalid')")
    c.execute((ROOT / "supabase/rollback/0016_dashboard.sql").read_text())
    assert db.migrate(Settings(database_url=url)) == ["0016_dashboard"]
