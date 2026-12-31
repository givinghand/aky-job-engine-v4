"""Checks every step of MANUAL_ACTIONS.md with read-only calls. Prints states and codes, never a value."""

from __future__ import annotations

import os
from collections.abc import Callable

import httpx

from ..adapters.gmail import Gmail, configured
from ..adapters.storage import SupabaseStorage
from ..adapters.todoist import Todoist
from ..database import Conn, scalar
from ..log import error_code
from ..security.crypto import fernet
from ..settings import Settings, data

Check = tuple[str, str, str, str]  # step in MANUAL_ACTIONS.md, name, DONE | TODO | OPTIONAL | FAIL, detail


def _probe(step: str, name: str, ready: bool, call: Callable[[], str], optional: bool = False) -> Check:
    if not ready:
        return step, name, "OPTIONAL" if optional else "TODO", "Tanımlı değil"
    try:
        return step, name, "DONE", call()
    except Exception as exc:
        return step, name, "FAIL", error_code(exc)


def _get(client: httpx.Client, url: str, **kw: object) -> str:
    r = client.get(url, **kw)  # type: ignore[arg-type]
    if r.status_code != 200:
        raise RuntimeError(f"HTTP_{r.status_code}")
    return "Anahtar çalışıyor"


def run(conn: Conn, s: Settings, client: httpx.Client | None = None) -> list[Check]:
    web = client or httpx.Client(timeout=30)
    env = os.environ.get

    def database() -> str:
        applied = scalar(conn, "select count(*) from schema_migrations")
        return f"{applied} migration uygulanmış"

    def bucket() -> str:
        info = SupabaseStorage(s, web)._call("GET", "/bucket/aky-private").json()
        if info.get("public"):
            raise RuntimeError("BUCKET_IS_PUBLIC")
        return "aky-private kovası özel"

    def key(name: str) -> str:
        fernet(env(name, ""), name)
        return "Geçerli"

    def gmail() -> str:
        Gmail().check()
        return "Uygulama şifresi çalışıyor"

    def todoist() -> str:
        t = Todoist(s, web)
        t._call("GET", f"/projects/{t.project}")
        return "Proje okunuyor"

    missing = [k for k, v in data("approved_answer_bank").items() if v is None]
    local = any(h in s.database_url for h in ("127.0.0.1", "localhost"))
    adzuna = {"app_id": env("ADZUNA_APP_ID", ""), "app_key": env("ADZUNA_APP_KEY", ""), "results_per_page": 1}
    return [
        _probe("1", "Supabase veritabanı", not local, database),
        _probe("3", "Supabase Storage", bool(s.supabase_url and s.storage_credential), bucket),
        _probe("2", "DATA_ENCRYPTION_KEY", bool(s.data_key), lambda: key("DATA_ENCRYPTION_KEY")),
        _probe("2", "BACKUP_ENCRYPTION_KEY", bool(env("BACKUP_ENCRYPTION_KEY")), lambda: key("BACKUP_ENCRYPTION_KEY")),
        _probe("2", "CV iletişim bilgileri", bool(s.candidate_email and s.candidate_phone), lambda: "Tanımlı"),
        _probe("4", "Gmail", configured(), gmail),
        _probe("6", "Todoist", bool(s.todoist_token), todoist),
        _probe(
            "8",
            "Adzuna",
            bool(adzuna["app_id"] and adzuna["app_key"]),
            lambda: _get(web, "https://api.adzuna.com/v1/api/jobs/gb/search/1", params=adzuna),
            True,
        ),
        _probe(
            "8",
            "Hunter",
            bool(s.hunter_key),
            lambda: _get(web, "https://api.hunter.io/v2/account", headers={"X-API-KEY": s.hunter_key}),
            True,
        ),
        (
            "8",
            "Yurt dışı cevapları",
            "OPTIONAL" if missing else "DONE",
            f"{len(missing)} cevap eksik" if missing else "Tam",
        ),
        (
            "7",
            "Canlı gönderim",
            "DONE" if not s.dry_run and s.outreach_enabled else "TODO",
            f"DRY_RUN={str(s.dry_run).lower()}, OUTREACH_SENDING_ENABLED={str(s.outreach_enabled).lower()}",
        ),
    ]


def markdown(checks: list[Check]) -> str:
    rows = "\n".join(f"| {a} | {b} | {c} | {d} |" for a, b, c, d in checks)
    return f"## Doctor\n\n| Adım | Kontrol | Durum | Ayrıntı |\n|---|---|---|---|\n{rows}\n"
