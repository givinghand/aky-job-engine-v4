"""The private profile is fetched whole and unchanged or the run stops. Two repositories never work at the same time."""

import json
import os
import shutil

import psycopg
import pytest
import yaml

from aky_job_engine import cli
from aky_job_engine import database as db
from aky_job_engine.adapters.storage import LocalStorage
from aky_job_engine.pipelines import profile, validate
from aky_job_engine.settings import ROOT, Settings, data, profile_dir
from aky_job_engine.state import engine

EXAMPLE = ROOT / "examples/profile"
HOSTED = "postgresql://postgres.abcdefghijklmnopqrst:x@aws.pooler.supabase.com:5432/postgres"
OLD, NEW = "o/old", "o/new"


@pytest.fixture
def private(tmp_path, monkeypatch):
    """A changed copy of the example stands in for the private profile, with its own lock."""
    folder, store = tmp_path / "mine", LocalStorage(tmp_path / "bucket")
    shutil.copytree(EXAMPLE, folder)
    person = json.loads((folder / "career_profile.json").read_text(encoding="utf-8"))
    person["name"] = "Private Person"
    (folder / "career_profile.json").write_text(json.dumps(person), encoding="utf-8")
    (folder / "archive").mkdir()
    (folder / "archive/master_v18.pdf").write_bytes(b"master")
    profile.upload(store, folder)
    monkeypatch.setenv("AKY_PROFILE_DIR", str(folder))
    want = {
        "master_text_sha256": validate.master_hash(),
        "cover_sha256": profile.sha((folder / "cover.pdf").read_bytes()),
        "masters": {"master_v18.pdf": profile.sha(b"master")},
    }
    monkeypatch.setattr(profile, "lock", lambda: want)
    monkeypatch.setenv("AKY_PROFILE_DIR", "")
    return store, want


def test_hosted_run_uses_the_private_profile_only(private):
    store, _ = private
    assert profile_dir() == EXAMPLE and data("career_profile")["name"] == "Alex Example"
    manifest = profile.activate(Settings(database_url=HOSTED), store)
    assert manifest and data("career_profile")["name"] == "Private Person"
    assert not (profile_dir() / "archive").exists()  # the masters are not laid out for a normal run
    assert os.stat(profile_dir()).st_mode & 0o077 == 0


def test_local_run_keeps_the_example(settings):
    assert profile.activate(settings) is None and profile_dir() == EXAMPLE


def test_check_builds_every_family_and_prints_no_text(private):
    store, _ = private
    profile.activate(Settings(database_url=HOSTED), store)
    out = profile.check(Settings(), store)
    assert out["master_text"] and out["master_files"] == {"master_v18.pdf": True} and len(out["cv_samples"]) == 5
    assert "Private" not in json.dumps(out)


def test_missing_changed_or_unlocked_content_stops_the_run(private, tmp_path):
    store, want = private
    hosted = Settings(database_url=HOSTED)
    with pytest.raises(profile.ProfileError, match="PROFILE_MISSING"):
        profile.activate(hosted, LocalStorage(tmp_path / "empty"))
    want["master_text_sha256"] = "0" * 64
    with pytest.raises(profile.ProfileError, match="MASTER_TEXT_CHANGED"):
        profile.activate(hosted, store)
    want["cover_sha256"] = "0" * 64
    with pytest.raises(profile.ProfileError, match="MASTER_COVER_CHANGED"):
        profile.activate(hosted, store)
    version = json.loads(store.get(profile.MANIFEST))["version"]
    store.put(f"profile/{version}/achievements.json", b"[]", "")
    with pytest.raises(profile.ProfileError, match="PROFILE_FILE_CHANGED"):
        profile.activate(hosted, store)


def test_hosted_run_without_storage_never_falls_back(settings):
    with pytest.raises(profile.ProfileError, match="PROFILE_STORAGE_NOT_CONFIGURED"):
        profile.activate(Settings(database_url=HOSTED, supabase_url="", storage_credential=""))


def test_incomplete_or_escaping_profile_is_refused(tmp_path):
    (tmp_path / "p").mkdir()
    with pytest.raises(profile.ProfileError, match="PROFILE_INCOMPLETE"):
        profile.upload(LocalStorage(tmp_path / "b"), tmp_path / "p")
    names = dict.fromkeys(profile.REQUIRED, "x") | {"../evil": "x"}
    LocalStorage(tmp_path / "b").put(profile.MANIFEST, json.dumps({"version": "v", "files": names}).encode(), "")
    with pytest.raises(profile.ProfileError, match="PROFILE_INCOMPLETE"):
        profile.fetch(LocalStorage(tmp_path / "b"), tmp_path / "out")


def test_the_lock_file_names_the_master():
    lock = yaml.safe_load((ROOT / "config/profile_lock.yaml").read_text())
    assert all(len(x) == 64 for x in (lock["master_text_sha256"], lock["cover_sha256"], *lock["masters"].values()))


def run(monkeypatch, capsys, repository, *args, slot="", dry="true"):
    monkeypatch.setenv("GITHUB_REPOSITORY", repository)
    monkeypatch.setenv("AKY_SLOT", slot)
    monkeypatch.setenv("DRY_RUN", dry)
    monkeypatch.setattr(engine.time, "sleep", lambda _s: None)
    code = cli.main(list(args))
    out = capsys.readouterr()
    return code, out.out + out.err


@pytest.fixture
def two(settings, conn, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", settings.database_url)
    conn.execute("insert into engines (repository, role) values (%s, 'ACTIVE')", (OLD,))
    conn.execute("update automation_state set scheduler_repository = %s", (OLD,))
    conn.commit()
    return conn


def test_candidate_may_be_tried_by_hand_but_has_no_schedule_and_no_live_run(two, monkeypatch, capsys):
    slot = db.scalar(two, "select to_char(latest_slot('inbox') at time zone 'UTC', 'YYYY-MM-DD\"T\"HH24:MI\"Z\"')")
    two.commit()
    assert "NOT_THE_ACTIVE" not in run(monkeypatch, capsys, NEW, "inbox")[1]
    for more in ({"slot": slot}, {"dry": "false"}):
        code, out = run(monkeypatch, capsys, NEW, "inbox", **more)
        assert code == 0 and "NOT_THE_ACTIVE_ENGINE" in out
    assert db.scalar(two, "select count(*) from schedule_slots") == 0  # the slot stays free for the active engine
    two.commit()
    assert "NOT_THE_ACTIVE" not in run(monkeypatch, capsys, OLD, "inbox", slot=slot)[1]
    code, out = run(monkeypatch, capsys, NEW, "scheduler", "on")
    assert code == 1 and "NOT_THE_ACTIVE_ENGINE" in out


def test_switch_archives_the_old_engine_in_one_step(two, monkeypatch, capsys):
    run(monkeypatch, capsys, NEW, "engine", "status")
    code, out = run(monkeypatch, capsys, NEW, "engine", "switch")
    assert code == 1 and "SWITCH_NOT_CONFIRMED" in out
    assert run(monkeypatch, capsys, NEW, "engine", "switch", "--confirm", "MAKE THIS REPOSITORY ACTIVE")[0] == 0
    roles = {r["repository"]: r["role"] for r in two.execute("select * from engines").fetchall()}
    assert roles == {OLD: "ARCHIVED", NEW: "ACTIVE"}
    assert db.scalar(two, "select scheduler_repository from automation_state") == NEW
    two.commit()
    assert "NOT_THE_ACTIVE_ENGINE" in run(monkeypatch, capsys, OLD, "inbox")[1]
    assert "NOT_THE_ACTIVE_ENGINE" not in run(monkeypatch, capsys, NEW, "inbox")[1]


def test_only_one_run_works_and_a_crash_frees_the_lock(two, settings, monkeypatch, capsys):
    monkeypatch.setattr(engine.time, "monotonic", iter(range(0, 10**6, 400)).__next__)
    other = psycopg.connect(settings.database_url, autocommit=True, options="-c search_path=aky")
    assert other.execute("select engine_lock()").fetchone()[0]
    code, out = run(monkeypatch, capsys, OLD, "inbox")
    assert code == 1 and "ENGINE_BUSY" in out
    other.close()
    assert run(monkeypatch, capsys, OLD, "inbox")[0] == 0


def test_switch_needs_the_work_lock_and_a_known_repository(two):
    with pytest.raises(psycopg.errors.RaiseException, match="ENGINE_LOCK_NEEDED"):
        two.execute("select engine_switch(%s)", (OLD,))
    two.rollback()
    two.execute("select engine_lock()")
    with pytest.raises(psycopg.errors.RaiseException, match="ENGINE_UNKNOWN"):
        two.execute("select engine_switch('o/never-seen')")
    two.rollback()


def test_first_repository_on_an_empty_database_is_active(conn):
    assert db.scalar(conn, "select engine_enter('fork/one', true, true)") == "OK"
    assert db.scalar(conn, "select role from engines") == "ACTIVE"
