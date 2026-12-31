from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path

import httpx
import psycopg
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from aky_job_engine import database as db
from aky_job_engine.settings import Settings

_REAL_REQUEST = httpx.HTTPTransport.handle_request
ADMIN = os.environ.get("TEST_DATABASE_URL", "")
SECRETS = ("DATABASE_URL", "SUPABASE_URL", "SUPABASE_STORAGE_CREDENTIAL", "TODOIST_API_TOKEN", "HUNTER_API_KEY",
           "GMAIL_APP_PASSWORD",
           "BACKUP_ENCRYPTION_KEY", "DATA_ENCRYPTION_KEY", "ADZUNA_APP_ID", "ADZUNA_APP_KEY", "DRY_RUN",
           "GITHUB_REPOSITORY", "AKY_SLOT", "AKY_PROFILE_DIR")  # fmt: skip


@pytest.fixture(autouse=True)
def clean_env(monkeypatch, tmp_path):
    """No test can see a real credential or reach the network by accident."""
    for name in SECRETS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SEARCH_AREAS", "ALL")  # the area has its own tests
    monkeypatch.setenv("AKY_VAR_DIR", str(tmp_path / "var"))

    def refuse(*_a, **_k):
        raise AssertionError("NETWORK_CALL_IN_TEST")

    monkeypatch.setattr("httpx.HTTPTransport.handle_request", refuse)


@pytest.fixture
def allow_loopback_httpx(clean_env, monkeypatch):
    """Lets httpx reach 127.0.0.1 and nothing else."""

    def guarded(self, request):
        if request.url.host not in {"127.0.0.1", "localhost"}:
            raise AssertionError(f"EXTERNAL_NETWORK_CALL_IN_TEST:{request.url.host}")
        return _REAL_REQUEST(self, request)

    monkeypatch.setattr("httpx.HTTPTransport.handle_request", guarded)


def _url(name: str) -> str:
    return ADMIN.rsplit("/", 1)[0] + "/" + name


@pytest.fixture(scope="session")
def template():
    if not ADMIN:
        if os.environ.get("CI"):
            pytest.fail("TEST_DATABASE_URL is required in CI")
        pytest.skip("TEST_DATABASE_URL not set")
    name = f"t_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute(f"create database {name}")
    db.migrate(Settings(database_url=_url(name)))
    yield name
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute(f"drop database {name} with (force)")


@pytest.fixture
def make_db(template):
    made = []

    def make() -> str:
        name = f"t_{uuid.uuid4().hex[:10]}"
        with psycopg.connect(ADMIN, autocommit=True) as c:
            c.execute(f"create database {name} template {template}")
        made.append(name)
        return _url(name)

    yield make
    with psycopg.connect(ADMIN, autocommit=True) as c:
        for name in made:
            c.execute(f"drop database {name} with (force)")


@pytest.fixture
def settings(make_db):
    return Settings(database_url=make_db())


@pytest.fixture
def conn(settings):
    with db.connect(settings) as c:
        yield c
