"""The owner's account for the dashboard, and the check of its locks on the hosted project. Returns codes, never an address or a token."""

from __future__ import annotations

import hashlib
import secrets
import uuid
from collections.abc import Callable
from typing import Any

import httpx

from ..adapters.gmail import Gmail
from ..adapters.storage import BUCKET
from ..database import Conn, audit, scalar
from ..settings import Settings

VIEWS = ("overview", "jobs", "companies", "motors", "cvs", "inbox")
LETTER = """Kontrol panelin hazır. Şifreni belirlemek için bu bağlantıyı aç:

{link}

Bağlantı bir kez çalışır ve yaklaşık bir saat geçerlidir. Sonra e-posta adresin ve belirlediğin şifreyle şu adresten girersin:
{page}

Süresi dolarsa veya şifreni unutursan GitHub'da Manual operation içinden dashboard-invite işlemini yeniden çalıştır.
Bu bağlantıyı kimseye iletme.
"""


class DashboardError(RuntimeError):
    pass


def _hash(email: str) -> str:
    return hashlib.sha256(email.strip().lower().encode()).hexdigest()


def page_address(repository: str) -> str:
    owner, _, name = repository.partition("/")
    if not owner or not name:
        raise DashboardError("REPOSITORY_MISSING")
    return f"https://{owner.lower()}.github.io/{name}/"


class Project:
    """The HTTP side of the hosted project, with the rights of the engine (`admin`) or of a browser (`browser`)."""

    def __init__(self, s: Settings, public_key: str = "", client: httpx.Client | None = None) -> None:
        if not s.supabase_url or not s.storage_credential:
            raise DashboardError("HOSTED_PROJECT_MISSING")
        self.base, self.key, self.public = s.supabase_url.rstrip("/"), s.storage_credential, public_key
        self.client = client or httpx.Client(timeout=30)

    def admin(self, method: str, path: str, body: Any = None) -> dict[str, Any]:
        headers = {"apikey": self.key}
        if self.key.startswith("eyJ"):
            headers["Authorization"] = f"Bearer {self.key}"
        r = self.client.request(method, f"{self.base}/auth/v1/admin/{path}", headers=headers, json=body)
        if r.status_code >= 400:
            raise DashboardError(f"AUTH_HTTP_{r.status_code}")
        return r.json() if r.content else {}

    def browser(self, method: str, path: str, body: Any = None, token: str = "") -> httpx.Response:  # nosec B107
        headers = {"apikey": self.public} | ({"Authorization": f"Bearer {token}"} if token else {})
        return self.client.request(method, self.base + path, headers=headers, json=body)

    def new_account(self, email: str, password: str) -> str:
        return str(
            self.admin("POST", "users", {"email": email, "password": password, "email_confirm": True}).get("id", "")
        )

    def one_time_code(self, email: str) -> str:
        code = str(self.admin("POST", "generate_link", {"type": "recovery", "email": email}).get("hashed_token") or "")
        if len(code) < 20:
            raise DashboardError("NO_ONE_TIME_CODE")
        return code


def invite(conn: Conn, s: Settings, project: Project, mail: Gmail, repository: str) -> dict[str, Any]:
    """First sign-in and forgotten password alike: one account for the owner's own address, and a one-time link to that mailbox."""
    email, page = s.candidate_email.strip().lower(), page_address(repository)
    if not email:
        raise DashboardError("OWNER_ADDRESS_MISSING")
    if project.client.get(page).status_code != 200:
        raise DashboardError("PAGE_NOT_PUBLISHED")
    conn.execute(
        """insert into dashboard_users (email_hash) values (%s)
           on conflict (email_hash) do update set invited_at = now(), revoked_at = null""",
        (_hash(email),),
    )
    conn.commit()  # the lock on new accounts asks this table from another connection
    uid = scalar(conn, "select id::text from auth.users where lower(email) = %s", (email,))
    made = uid is None
    if made:
        uid = project.new_account(email, secrets.token_urlsafe(48))  # replaced by the owner's own
    conn.execute("update dashboard_users set user_id = %s where email_hash = %s", (uid, _hash(email)))
    link = f"{page}#davet={project.one_time_code(email)}"
    mail.send(
        email, "Kontrol paneli: şifreni belirle", LETTER.format(link=link, page=page), f"owner:{uuid.uuid4().hex}"
    )
    audit(conn, "dashboard", 0, "DASHBOARD_INVITED")
    conn.commit()
    return {"account": "MADE" if made else "KEPT", "link": "MAILED_TO_OWNER"}


def revoke(conn: Conn) -> dict[str, Any]:
    """Every open session loses its access with the next request. An invitation opens the door again."""
    n = conn.execute("update dashboard_users set revoked_at = now() where revoked_at is null").rowcount
    audit(conn, "dashboard", 0, "DASHBOARD_REVOKED")
    conn.commit()
    return {"revoked": n}


def _owner(
    project: Project, action: str, token: str = "", args: dict[str, Any] | None = None, request: str | None = None
) -> httpx.Response:  # nosec B107
    body = {"p_action": action, "p_args": args or {}, "p_request": request}
    return project.browser("POST", "/rest/v1/rpc/aky_owner", body, token)


def _confirmed_action(conn: Conn, project: Project, token: str, expect: Callable[..., None]) -> None:
    """One real intervention through the panel's function, on an invented platform that is removed afterwards."""
    name, request = f"company:panel-check-{secrets.token_hex(6)}.example.com", str(uuid.uuid4())
    paused = "select status from platform_health where platform = %s"
    conn.execute("insert into platform_health_worlds (platform, status) values (%s, 'AUTH_REQUIRED')", (name,))
    conn.commit()
    try:
        args = {"platform": name, "confirm": True}
        first = _owner(project, "platform_ready", token, args, request)
        expect("confirmed_action", first.status_code == 200, first.status_code)
        expect("confirmed_action_took_effect", scalar(conn, paused, (name,)) == "HEALTHY")
        again = _owner(project, "platform_ready", token, args, request)
        expect("same_request_done_once", again.status_code == 200 and again.content == first.content, again.status_code)
    finally:
        conn.rollback()
        conn.execute("delete from owner_actions where request_id = %s", (request,))
        conn.execute("delete from platform_health_worlds where platform = %s", (name,))
        conn.commit()


def check(conn: Conn, project: Project) -> dict[str, Any]:
    """Tries the locks from outside, as a stranger, as an invited person and as a revoked one. Uses its own invented account and removes it."""
    if not project.public.startswith(("sb_publishable_", "eyJ")):
        raise DashboardError("SUPABASE_PUBLISHABLE_KEY_MISSING")
    out: dict[str, Any] = {}
    failed: list[str] = []

    def expect(name: str, ok: bool, seen: Any = "") -> None:
        out[name] = "PASS" if ok else f"FAIL {seen}".strip()
        if not ok:
            failed.append(name)

    def lock(name: str, sql: str) -> bool:
        there = bool(scalar(conn, sql))
        expect(name, there, "NOT_THERE")
        return there

    def view(name: str, token: str = "") -> httpx.Response:  # nosec B107
        return project.browser("POST", "/rest/v1/rpc/aky_dashboard", {"p_view": name, "p_args": {}}, token)

    signup_lock = lock("signup_lock", "select 1 from pg_trigger where tgname = 'aky_only_invited' and tgenabled = 'O'")
    lock("file_rule", "select 1 from pg_policies where schemaname = 'storage' and policyname = 'aky_dashboard_cv'")
    lock("bucket_private", "select 1 from storage.buckets where id = 'aky-private' and not public")
    open_tables = scalar(conn, "select count(*) from pg_tables where schemaname = 'aky' and not rowsecurity")
    expect("tables_locked", open_tables == 0, open_tables)
    others = "select count(*) from auth.users where id not in (select user_id from dashboard_users where user_id is not null)"
    out["other_accounts"] = scalar(conn, others)

    r = view("overview")
    expect("anonymous_view_refused", r.status_code in (401, 403), r.status_code)
    r = _owner(project, "list")
    expect("anonymous_owner_refused", r.status_code in (401, 403), r.status_code)
    r = project.client.get(
        project.base + "/rest/v1/job_postings?limit=1", headers={"apikey": project.public, "Accept-Profile": "aky"}
    )
    expect("anonymous_table_refused", r.status_code in (401, 403, 404, 406), r.status_code)

    # Would a browser on the published page be allowed to ask? (CORS)
    ask = {"Origin": "https://example.github.io", "Access-Control-Request-Method": "POST",
           "Access-Control-Request-Headers": "apikey,authorization,content-type"}  # fmt: skip
    for part, path in {
        "sign_in": "/auth/v1/token?grant_type=password",
        "data": "/rest/v1/rpc/aky_dashboard",
        "files": f"/storage/v1/object/sign/{BUCKET}/jobs/1/v1/a.pdf",
    }.items():
        r = project.client.request("OPTIONS", project.base + path, headers=ask)
        given = {k: r.headers.get(f"access-control-allow-{k}", "").lower() for k in ("origin", "headers")}
        ok = given["origin"] in ("*", ask["Origin"]) and (given["headers"] == "*" or "apikey" in given["headers"])
        expect(f"browser_may_ask_{part}", ok, r.status_code)

    name = f"panel-check-{secrets.token_hex(8)}"
    email, stranger, password = f"{name}@example.invalid", f"{name}-x@example.invalid", secrets.token_urlsafe(32)
    everyone = "select count(*) from auth.users"
    before = scalar(conn, everyone)
    if signup_lock:  # without the lock these would leave accounts behind
        r = project.browser("POST", "/auth/v1/signup", {"email": stranger, "password": password})
        expect("signup_refused", r.status_code >= 400, r.status_code)
        try:
            project.new_account(stranger, password)
            expect("uninvited_account_refused", False, "MADE")
        except DashboardError:
            expect("uninvited_account_refused", True)
        expect("no_account_left", scalar(conn, everyone) == before)

    conn.execute("insert into dashboard_users (email_hash) values (%s)", (_hash(email),))
    conn.commit()
    uid = ""
    try:
        uid = project.new_account(email, password)
        conn.execute("update dashboard_users set user_id = %s where email_hash = %s", (uid, _hash(email)))
        conn.commit()
        r = project.browser("POST", "/auth/v1/verify", {"token_hash": project.one_time_code(email), "type": "recovery"})
        expect("one_time_link", r.status_code == 200, r.status_code)
        r = project.browser("POST", "/auth/v1/token?grant_type=password", {"email": email, "password": password})
        expect("password_sign_in", r.status_code == 200, r.status_code)
        token = r.json().get("access_token", "") if r.status_code == 200 else ""
        if token:
            _signed_in(conn, project, token, email, view, expect)
    finally:
        conn.rollback()
        if uid:
            project.admin("DELETE", f"users/{uid}")
        conn.execute("delete from dashboard_users where email_hash = %s", (_hash(email),))
        conn.commit()
    expect("check_account_removed", scalar(conn, everyone) == before)
    return out | {"failed": failed}


def _signed_in(
    conn: Conn,
    project: Project,
    token: str,
    email: str,
    view: Callable[..., httpx.Response],
    expect: Callable[..., None],
) -> None:
    answers = {v: view(v, token).status_code for v in VIEWS}
    expect("invited_reads_views", set(answers.values()) == {200}, [k for k, v in answers.items() if v != 200])
    # One read of the intervention list, one action that lacks the confirmation, and one confirmed action on invented data.
    r = _owner(project, "list", token)
    expect("owner_list", r.status_code == 200, r.status_code)
    r = _owner(project, "requeue", token)
    expect("unconfirmed_action_refused", r.status_code == 400, r.status_code)
    _confirmed_action(conn, project, token, expect)

    def sign(path: str) -> int:
        return project.browser("POST", f"/storage/v1/object/sign/{BUCKET}/{path}", {"expiresIn": 60}, token).status_code

    path = scalar(
        conn,
        """select f.path from cv_files f join storage.objects o on o.bucket_id = %s and o.name = f.path
           where f.deleted_at is null order by f.variant_id desc limit 1""",
        (BUCKET,),
    )
    if path:
        expect("cv_link", sign(path) == 200, "NOT_SIGNED")
    for area in ("profile", "backups"):
        hidden = scalar(
            conn,
            "select name from storage.objects where bucket_id = %s and name like %s limit 1",
            (BUCKET, area + "/%"),
        )
        if hidden:
            expect(f"{area}_link_refused", sign(hidden) >= 400, "SIGNED")
    conn.execute("update dashboard_users set revoked_at = now() where email_hash = %s", (_hash(email),))
    conn.commit()
    expect("revoked_refused", view("overview", token).status_code in (401, 403), "ANSWERED")
    expect("revoked_owner_refused", _owner(project, "list", token).status_code in (401, 403), "ANSWERED")
    conn.execute("update dashboard_users set revoked_at = null where email_hash = %s", (_hash(email),))
    conn.commit()
    expect("allowed_again", view("overview", token).status_code == 200, "REFUSED")
    project.browser("POST", "/auth/v1/logout?scope=local", None, token)
    expect("signed_out_refused", view("overview", token).status_code in (401, 403), "ANSWERED")
