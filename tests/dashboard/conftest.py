"""An invented Supabase project on this machine: the real migrations and rights, a stand-in for its HTTP side, and the built panel."""

from __future__ import annotations

import functools
import hashlib
import http.server
import json
import os
import re
import secrets
import shutil
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import build_dashboard
import demo
import psycopg
import pytest
from psycopg.rows import dict_row

from aky_job_engine import database as db
from aky_job_engine.pipelines import registry
from aky_job_engine.settings import Settings

HERE = Path(__file__).parent
EMAIL, PASSWORD = "me@example.invalid", "correct horse battery"
KEY = "sb_publishable_" + "x" * 24
SERVICE_KEY = "test-service-key"
EVIL = "<img src=x onerror=\"document.title='HACKED'\">"


def _hash(email: str) -> str:
    return hashlib.sha256(email.encode()).hexdigest()


class Project:
    def __init__(self, url: str) -> None:
        self.url, self.down, self.sleeping = url, False, 0.0
        self.passwords = {EMAIL: PASSWORD}
        self.codes: dict[str, str] = {}
        self.ttl = 3600
        self.signed: list[tuple[str, int]] = []
        self.tokens: dict[str, dict] = {}
        with self.admin() as c:
            c.execute("insert into aky.dashboard_users (email_hash) values (%s)", (_hash(EMAIL),))
            self.owner = str(
                c.execute("insert into auth.users (email) values (%s) returning id", (EMAIL,)).fetchone()["id"]
            )
            c.execute("update aky.dashboard_users set user_id = %s", (self.owner,))

    def admin(self):
        return psycopg.connect(self.url, row_factory=dict_row, autocommit=True)

    def stranger(self) -> str:
        """An account of somebody who was never invited, made while the lock was off."""
        with self.admin() as c:
            c.execute("alter table auth.users disable trigger aky_only_invited")
            uid = c.execute("insert into auth.users (email) values ('other@example.invalid') returning id").fetchone()[
                "id"
            ]
            c.execute("alter table auth.users enable trigger aky_only_invited")
        return str(uid)

    def claims(self, user: str | None = None) -> dict:
        user = user or self.owner
        with self.admin() as c:
            sid = c.execute("insert into auth.sessions (user_id) values (%s) returning id", (user,)).fetchone()["id"]
        return {"sub": user, "role": "authenticated", "session_id": str(sid)}

    def ask(self, sql: str, params=(), claims: dict | None = None, role: str = "authenticated"):  # type: ignore[no-untyped-def]
        """One request, the way the Data API runs it."""
        with psycopg.connect(self.url, row_factory=dict_row) as c:
            c.execute("select set_config('request.jwt.claims', %s, true)", (json.dumps(claims or {"role": role}),))
            c.execute(f"set local role {role}")
            return c.execute(sql, params).fetchall()

    def view(self, name: str, claims: dict, **args):  # type: ignore[no-untyped-def]
        return self.ask("select public.aky_dashboard(%s, %s) as r", (name, json.dumps(args)), claims)[0]["r"]["data"]

    def code(self, email: str = EMAIL) -> str:
        code = secrets.token_hex(28)
        self.codes[code] = email
        return code

    def session(self, email: str = EMAIL) -> dict:
        with self.admin() as c:
            uid = c.execute("select id::text as id from auth.users where email = %s", (email,)).fetchone()["id"]
        t = secrets.token_hex(16)
        self.tokens[t] = self.claims(uid) | {"email": email}
        return {"access_token": t, "refresh_token": "r" + t, "expires_in": self.ttl}


STUB_PDF = b"%PDF-1.4 stub %%EOF"


def handler(p: Project) -> type:
    class Api(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):  # type: ignore[no-untyped-def]
            pass

        def answer(self, status: int, body=None) -> None:  # type: ignore[no-untyped-def]
            raw = b"" if body is None else json.dumps(body, default=str).encode()
            self.send_response(status)
            for k, v in (("access-control-allow-origin", "*"), ("access-control-allow-headers", "apikey, authorization, content-type"), ("access-control-allow-methods", "*"),
                         ("content-type", "application/json"), ("content-length", str(len(raw)))):  # fmt: skip
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(raw)

        def do_OPTIONS(self) -> None:
            self.answer(204)

        def do_PUT(self) -> None:
            self.do_POST()

        def do_GET(self) -> None:  # a signed link, or a table through the Data API: its schema is not exposed
            if self.path.startswith("/storage/v1/object/sign/"):
                self.send_response(200)
                for k, v in (("access-control-allow-origin", "*"), ("content-type", "application/pdf"), ("content-length", str(len(STUB_PDF)))):  # fmt: skip
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(STUB_PDF)
                return
            self.answer(406, {"code": "PGRST106"})

        def do_DELETE(self) -> None:
            if self.headers.get("apikey") != SERVICE_KEY:
                return self.answer(401)
            with p.admin() as c:
                c.execute("delete from auth.users where id = %s", (self.path.rsplit("/", 1)[1],))
            self.answer(200, {})

        def service(self, path: str, body: dict) -> None:
            if path.endswith("/generate_link"):
                return self.answer(200, {"hashed_token": p.code(body["email"])})
            self.account(body)

        def account(self, body: dict) -> None:
            try:
                with p.admin() as c:
                    uid = c.execute("insert into auth.users (email) values (%s) returning id::text as id", (body["email"],)).fetchone()["id"]  # fmt: skip
            except psycopg.errors.RaiseException:
                return self.answer(500, {"msg": "Database error creating new user"})
            p.passwords[body["email"]] = body["password"]
            self.answer(200, {"id": uid})

        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers.get("content-length") or 0)) or b"{}")
            url = urlsplit(self.path)
            claims = p.tokens.get((self.headers.get("authorization") or "").removeprefix("Bearer "))
            if p.down:
                self.close_connection = True
                return self.connection.close()
            time.sleep(p.sleeping)
            if url.path.startswith("/auth/v1/admin/") and self.headers.get("apikey") == SERVICE_KEY:
                return self.service(url.path, body)
            if self.headers.get("apikey") != KEY:
                return self.answer(401, {"message": "Invalid API key"})
            if url.path == "/auth/v1/token" and "password" in url.query:
                good = p.passwords.get(body["email"]) == body["password"]
                return (
                    self.answer(200, p.session(body["email"]))
                    if good
                    else self.answer(400, {"error_code": "invalid_credentials"})
                )
            if url.path == "/auth/v1/token":
                old = p.tokens.pop(str(body.get("refresh_token"))[1:], None)
                return self.answer(200, p.session(old["email"])) if old else self.answer(400, {"error_code": "refresh_token_not_found"})  # fmt: skip
            if url.path == "/auth/v1/verify":
                email = p.codes.pop(body["token_hash"], "") if body["type"] == "recovery" else ""
                return self.answer(200, p.session(email)) if email else self.answer(403, {"error_code": "otp_expired"})
            if url.path == "/auth/v1/signup":
                return self.account(body)
            if not claims:
                return self.answer(401, {"message": "JWT expired"})
            if url.path == "/auth/v1/user":
                if len(body["password"]) < 14:
                    return self.answer(422, {"error_code": "weak_password"})
                p.passwords[claims["email"]] = body["password"]
                return self.answer(200, {})
            if url.path == "/auth/v1/logout":
                with p.admin() as c:
                    c.execute("delete from auth.sessions where id = %s", (claims["session_id"],))
                return self.answer(204)
            if url.path == "/rest/v1/rpc/aky_dashboard":
                try:
                    return self.answer(200, p.ask("select public.aky_dashboard(p_view => %s, p_args => %s) as r", (body["p_view"], json.dumps(body["p_args"])), claims)[0]["r"])  # fmt: skip
                except psycopg.errors.InsufficientPrivilege as exc:
                    return self.answer(403, {"code": "42501", "message": exc.diag.message_primary})
            if url.path.rsplit("/", 1)[1] in ("aky_job_facts", "aky_posting", "aky_portal", "aky_offer"):
                name = url.path.rsplit("/", 1)[1]
                args = ", ".join(f"{k} => %s" for k in body if k.isidentifier())
                try:
                    return self.answer(200, p.ask(f"select public.{name}({args}) as r", tuple(body.values()), claims)[0]["r"])  # fmt: skip
                except psycopg.errors.UndefinedFunction:
                    return self.answer(404, {"code": "PGRST202"})
                except psycopg.errors.RaiseException as exc:
                    return self.answer(400, {"code": "P0001", "message": exc.diag.message_primary})
                except psycopg.errors.InsufficientPrivilege as exc:
                    return self.answer(403, {"code": "42501", "message": exc.diag.message_primary})
            if url.path == "/rest/v1/rpc/aky_daily":
                try:
                    return self.answer(200, p.ask("select public.aky_daily(%s) as r", (json.dumps(body["p_args"]),), claims)[0]["r"])  # fmt: skip
                except psycopg.errors.RaiseException as exc:
                    return self.answer(400, {"code": "P0001", "message": exc.diag.message_primary})
                except psycopg.errors.InsufficientPrivilege as exc:
                    return self.answer(403, {"code": "42501", "message": exc.diag.message_primary})
            if url.path == "/rest/v1/rpc/aky_assistant":
                try:
                    return self.answer(200, p.ask("select public.aky_assistant(%s, %s, %s) as r", (body["p_method"], body["p_path"], json.dumps(body["p_body"])), claims)[0]["r"])  # fmt: skip
                except psycopg.errors.InsufficientPrivilege as exc:
                    return self.answer(403, {"code": "42501", "message": exc.diag.message_primary})
            if url.path == "/rest/v1/rpc/aky_owner":
                try:
                    return self.answer(200, p.ask("select public.aky_owner(%s, %s, %s) as r", (body["p_action"], json.dumps(body["p_args"]), body["p_request"]), claims)[0]["r"])  # fmt: skip
                except psycopg.errors.InsufficientPrivilege as exc:
                    return self.answer(403, {"code": "42501", "message": exc.diag.message_primary})
                except psycopg.errors.RaiseException as exc:
                    return self.answer(400, {"code": "P0001", "message": exc.diag.message_primary})
            if m := re.match(r"/storage/v1/object/sign/aky-private/(.+)", url.path):
                if not p.ask("select 1 from storage.objects where bucket_id = 'aky-private' and name = %s", (m[1],), claims):  # fmt: skip
                    return self.answer(400, {"message": "Object not found"})
                p.signed.append((m[1], body["expiresIn"]))
                return self.answer(200, {"signedURL": f"/object/sign/aky-private/{m[1]}?token=t"})
            self.answer(404)

    return Api


def serve(cls) -> tuple[http.server.ThreadingHTTPServer, str]:  # type: ignore[no-untyped-def]
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), cls)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


def new_database(template: str | None = None) -> str:
    admin = os.environ.get("TEST_DATABASE_URL", "")
    if not admin:
        if os.environ.get("CI"):
            pytest.fail("TEST_DATABASE_URL is required in CI")
        pytest.skip("TEST_DATABASE_URL not set")
    name = f"t_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(admin, autocommit=True) as c:
        c.execute(f"create database {name}" + (f" template {template}" if template else ""))
    return admin.rsplit("/", 1)[0] + "/" + name


def drop(url: str) -> None:
    with psycopg.connect(os.environ["TEST_DATABASE_URL"], autocommit=True) as c:
        c.execute(f"drop database {url.rsplit('/', 1)[1]} with (force)")


@pytest.fixture(scope="session")
def hosted():
    """Migrated as on the hosted project, no rows yet."""
    url = new_database()
    with psycopg.connect(url, autocommit=True) as c:
        c.execute((HERE / "supabase_stub.sql").read_text())
    db.migrate(Settings(database_url=url))
    yield url.rsplit("/", 1)[1]
    drop(url)


@pytest.fixture
def bare_project():
    """The hosted project before the engine came: no schema of ours."""
    url = new_database()
    with psycopg.connect(url, autocommit=True) as c:
        c.execute((HERE / "supabase_stub.sql").read_text())
        yield url, c
    drop(url)


@pytest.fixture
def empty_project(hosted):
    url = new_database(hosted)
    yield Project(url)
    drop(url)


@pytest.fixture(scope="session")
def filled(hosted, tmp_path_factory):
    url = new_database(hosted)
    with pytest.MonkeyPatch.context() as m:
        m.setenv("SEARCH_AREAS", "ALL")
        m.setenv("AKY_VAR_DIR", str(tmp_path_factory.mktemp("var")))
        m.delenv("SUPABASE_URL", raising=False)
        s = Settings(database_url=url)
        with db.connect(s) as c:
            fill(c, s)
    yield url.rsplit("/", 1)[1]
    drop(url)


def fill(c, s) -> None:  # type: ignore[no-untyped-def]
    registry.load(c)
    demo.pipeline(c, s)
    c.execute("insert into storage.objects (bucket_id, name) select 'aky-private', path from cv_files")
    c.execute("insert into storage.objects (bucket_id, name) values ('aky-private', 'profile/abc/cover.pdf'), ('aky-private', 'backups/a.enc'), ('other', 'jobs/1/v1/a.pdf')")  # fmt: skip
    # One real confirmed application, and one real one whose end nobody knows, next to the simulated ones.
    c.execute("""insert into applications (job_id, company_id, dry_run, provider, submission_mode, state, receipt_id, confirmation_source)
        select id, company_id, false, 'manual', 'MANUAL_ONLY', 'APPLIED_CONFIRMED', 'R-1', 'USER_CONFIRMED' from job_postings where status = 'SHORTLISTED' order by id limit 1""")  # fmt: skip
    c.execute("""insert into applications (job_id, company_id, dry_run, provider, submission_mode, state)
        select id, company_id, false, 'manual', 'MANUAL_ONLY', 'SUBMITTED_UNVERIFIED' from job_postings where status = 'SHORTLISTED' order by id desc limit 1""")  # fmt: skip
    c.execute("insert into manual_actions (action_key, reason, instructions, dry_run, todoist_task_id, job_id) select 'x', 'CHECK_RECEIPT', 'Look.', false, 'abc123', min(id) from job_postings")  # fmt: skip
    c.execute("insert into answer_keys (key, state) values ('notice_period', 'ASK_OWNER'), ('languages', 'APPROVED') on conflict (key) do update set state = excluded.state")  # fmt: skip
    # What a posting from the internet may carry.
    c.execute("update job_postings set title = %s, url = 'javascript:alert(1)' where status = 'REVIEW_REQUIRED'", (EVIL,))  # fmt: skip
    for motor, counts in {
        "discovery": {"fetched": 120, "new": 4, "sources_failed": 1},
        "cv": {"cv_built": 3, "cv_failed": 0, "errors": 0},
        "audit": {"problems": ["SOURCE_FAILED"]},
        "cleanup": {"mode": "WOULD_DELETE", "due": {"packs": 0}, "deleted": {"files": 0}, "totals": {"packs_made": 4}},
    }.items():
        c.execute("insert into motor_runs (motor, dry_run, run_ref, started_at, finished_at, outcome, counts) values (%s, true, '1', now() - interval '40 seconds', now(), 'OK', %s)", (motor, json.dumps(counts)))  # fmt: skip
    c.execute("insert into motor_runs (motor, dry_run, run_ref, finished_at, outcome, code) values ('inbox', true, '1', now(), 'FAILED', 'GMAIL_NETWORK')")  # fmt: skip
    c.execute("insert into workflow_runs (github_run_id, workflow, dry_run, finished_at, exit_status) values ('1', 'process', true, now(), 'OK')")  # fmt: skip
    c.execute("insert into storage_samples (area, files, bytes) values ('jobs', 16, 725228), ('profile', 17, 850000), ('backups', 2, 2170000)")  # fmt: skip
    c.commit()


@pytest.fixture
def project(filled):
    url = new_database(filled)
    yield Project(url)
    drop(url)


@pytest.fixture(scope="module")  # one Playwright at a time: the operator tests start their own
def browser():
    from playwright.sync_api import Error, sync_playwright

    with sync_playwright() as play:
        found = None
        for how in ({"channel": "chrome"}, {"executable_path": shutil.which("chromium") or "/opt/pw-browsers/chromium"}):  # fmt: skip
            try:
                found = play.chromium.launch(**how)
                break
            except Error:
                continue
        if found is None:
            if os.environ.get("CI"):
                pytest.fail("a browser is required in CI")
            pytest.skip("no browser")
        yield found
        found.close()


@pytest.fixture
def panel(tmp_path, request):
    """Gives a function that serves the built panel for a project, below a path as on GitHub Pages."""
    servers = []

    def start(p: Project) -> str:
        api, address = serve(handler(p))
        root = tmp_path / "site"
        build_dashboard.build(root / "aky", address, KEY, "example/engine", local=True)

        class Pages(http.server.SimpleHTTPRequestHandler):
            def log_message(self, *a):  # type: ignore[no-untyped-def]
                pass

        pages, base = serve(functools.partial(Pages, directory=str(root)))
        servers.extend((api, pages))
        return base + "/aky/"

    yield start
    for s in servers:
        s.shutdown()
