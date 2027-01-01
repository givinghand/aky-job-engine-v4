"""The life of a CV pack on synthetic postings, an invented person and files in a temporary folder."""

from __future__ import annotations

import dataclasses
import json
import shutil
import threading
from datetime import UTC, datetime

import demo
import httpx
import psycopg
import pytest

from aky_job_engine import cli
from aky_job_engine import database as db
from aky_job_engine.adapters.storage import LocalStorage, StorageError, SupabaseStorage, storage
from aky_job_engine.pipelines import archive, classify, cleanup, outreach, packs, profile, report, submit, tailor
from aky_job_engine.settings import ROOT, Settings, config
from aky_job_engine.state import motors
from aky_job_engine.state.transitions import transition

PRIVATE = {"profile/master_v18.pdf": b"%PDF- V18", "profile/manifest.json": b"{}", "backups/aky.enc": b"backup"}


class Mailbox:
    """The owner's mailbox. `seen` off: the copy never shows up in the Sent folder."""

    def __init__(self):
        self.sent, self.seen, self.error = {}, True, None

    def send(self, to, subject, body, key, thread_id=None, files=()):
        if self.error:
            raise self.error
        self.sent.setdefault(key, []).append((to, files))
        return f"<{key}@x>"

    def find_sent(self, key, subject):
        return f"<{key}@x>" if self.seen and key in self.sent else None


class World:
    def __init__(self, conn, settings):
        self.conn, self.store, self.mail = conn, storage(settings), Mailbox()
        self.dry = dataclasses.replace(settings, candidate_email="me@example.invalid", candidate_phone="+90 000")
        self.real = dataclasses.replace(self.dry, dry_run=False, cv_delete=True)
        self.apps = [r["id"] for r in conn.execute("select id from applications order by id").fetchall()]

    def run(self, s=None):
        return cleanup.run(self.conn, s or self.real, self.store, mail=self.mail)

    def pack(self, app):
        return db.one(self.conn, "select k.* from cv_packs k join applications a on a.cv_variant_id = k.variant_id where a.id = %s", (app,))  # fmt: skip

    def files(self):
        return set(self.store.sizes("jobs"))

    def applied(self, app, real=True):
        if real:
            self.conn.execute("update applications set dry_run = false where id = %s", (app,))
        transition(self.conn, "applications", app, "SUBMITTED_UNVERIFIED", submitted_at=datetime.now(UTC))
        how = {"receipt_id": "R-100", "confirmation_source": "PORTAL_ID"} if real else {"receipt_id": "SIM-1", "confirmation_source": "SIMULATED"}  # fmt: skip
        transition(self.conn, "applications", app, "APPLIED_CONFIRMED", **how)
        self.conn.execute("update manual_actions set resolved_at = now() where application_id = %s or job_id = (select job_id from applications where id = %s)", (app, app))  # fmt: skip
        self.conn.commit()

    def later(self, hours):
        """Time goes by for everything the rules look at."""
        by = f"interval '{hours} hours'"
        for table, columns in {
            "cv_variants": ("created_at", "restored_at"),
            "applications": ("created_at", "updated_at"),
            "cv_archives": ("sent_at", "verified_at"),
        }.items():
            sets = ", ".join(f"{c} = {c} - {by}" for c in columns)
            self.conn.execute(f"update {table} set {sets}")
        self.conn.commit()


@pytest.fixture
def world(conn, settings):
    demo.collect(conn)
    classify.run(conn)
    tailor.run(conn, dataclasses.replace(settings, candidate_email="me@example.invalid", candidate_phone="+90 000"))
    submit.run(conn, settings)
    w = World(conn, settings)
    for path, raw in PRIVATE.items():
        w.store.put(path, raw, "application/pdf")
    return w


def test_the_record_of_a_pack(world):
    p = world.pack(world.apps[0])
    assert p["posting_url"].startswith("https://") and p["master"] == "V18" and len(p["master_sha256"]) == 64
    assert set(p["file_hashes"]) == {"cv_pdf", "cv_docx", "cover_letter_pdf", "cover_letter_docx"}
    assert (p["application_state"], p["world"], p["archive_state"]) == ("MANUAL_ONLY", "SIMULATED", "NOT_NEEDED")
    assert (p["delete_state"], p["protected_by"], p["due_at"]) == ("PROTECTED", "MANUAL_HANDOFF", None)
    assert p["policy"] == "IN_USE"
    assert p["files"] == p["files_stored"] == 4 and p["bytes_stored"] > 10_000 and p["can_be_made_again"]


def test_the_whole_life_of_a_real_application(world):
    app = world.apps[0]
    world.applied(app)
    assert world.pack(app)["protected_by"] == "ARCHIVE_PENDING"
    first = world.run()
    assert first["archive"] == {"verified": 1, "waiting": 0, "failed": 0} and first["deleted"]["packs"] == 0
    ((to, files),) = next(iter(world.mail.sent.values()))
    assert to == "me@example.invalid" and len(files) == 4
    world.later(47)
    assert world.run()["deleted"]["packs"] == 0 and world.pack(app)["delete_state"] == "SCHEDULED"
    world.later(1)
    before = world.files()
    done = world.run()
    assert done["deleted"]["files"] == 4 and done["due"]["by_policy"] == {"applied": 1} and done["deleted"]["bytes"] > 0
    assert len(before - world.files()) == 4 and world.pack(app)["delete_state"] == "DELETED"
    # again: nothing is deleted twice, mailed twice or counted twice
    again = world.run()
    assert again["deleted"] == {"packs": 0, "files": 0, "bytes": 0} and sum(map(len, world.mail.sent.values())) == 1
    assert db.scalar(world.conn, "select count(*) from audit_log where event_code = 'FILES_DELETED'") == 1
    assert {p: world.store.get(p) for p in PRIVATE} == PRIVATE
    assert world.pack(app)["content_hash"] and world.pack(app)["file_hashes"]  # what was sent stays on record


def test_dry_run_names_what_it_would_delete_and_deletes_nothing(world):
    app = world.apps[0]
    world.applied(app)
    world.run(world.dry)
    world.later(1000)
    before = world.files()
    out = world.run(world.dry)
    assert (out["mode"], out["due"]["files"], out["deleted"]["files"]) == ("WOULD_DELETE", 4, 0)
    assert world.files() == before and world.pack(app)["delete_state"] == "DUE"


@pytest.mark.parametrize("trouble", ["mail_refused", "never_seen", "no_mailbox", "file_changed"])
def test_no_copy_no_deletion(world, trouble):
    app = world.apps[0]
    world.applied(app)
    if trouble == "mail_refused":
        world.mail.error = RuntimeError("private detail")
    elif trouble == "never_seen":
        world.mail.seen = False
    elif trouble == "no_mailbox":
        world.mail = None
    else:
        world.store.put(db.scalar(world.conn, "select path from cv_files f join applications a on a.cv_variant_id = f.variant_id where a.id = %s and kind = 'cv_pdf'", (app,)), b"%PDF- other", "application/pdf")  # fmt: skip
    before = world.files()
    for _ in range(7):
        world.run()
        world.later(1000)
    p = world.pack(app)
    assert p["delete_state"] == "PROTECTED" and world.files() == before
    failed = trouble in ("mail_refused", "never_seen")
    assert p["protected_by"] == ("ARCHIVE_FAILED" if failed else "ARCHIVE_PENDING")
    assert ("CV_ARCHIVE_FAILED" in report.health(world.conn, world.real)) == failed
    if trouble == "never_seen":
        assert sum(map(len, world.mail.sent.values())) == archive.ATTEMPTS
    if failed:  # the reason is gone and the owner asks for another try
        world.mail = Mailbox()
        a = cli.parser().parse_args(["cv", "archive-again", "--job", str(p["job_id"])])
        assert cli._cv(world.conn, world.real, a) == {"archives": 1}
        world.conn.commit()
        assert world.run()["archive"]["verified"] == 1


def test_a_run_that_died_after_sending_does_not_send_again(world):
    app = world.apps[0]
    world.applied(app)
    v = world.pack(app)["variant_id"]
    world.conn.execute("insert into cv_archives (application_id, variant_id, attempts) values (%s, %s, 1)", (app, v))
    world.mail.sent[f"archive:{app}:{v}"] = [("me@example.invalid", ())]
    assert world.run()["archive"]["verified"] == 1 and len(world.mail.sent[f"archive:{app}:{v}"]) == 1


@pytest.mark.parametrize(
    ("state", "why"),
    [
        ("MANUAL_ONLY", "MANUAL_HANDOFF"),
        ("WAITING_USER_ANSWER", "WAITING_FOR_OWNER"),
        ("SUBMITTING", "RESULT_UNCERTAIN"),
        ("SUBMITTED_UNVERIFIED", "RESULT_UNCERTAIN"),
        ("SUBMIT_READY", "APPLICATION_ACTIVE"),
        ("SUBMISSION_FAILED", "APPLICATION_ACTIVE"),
        ("DOCUMENTS_READY", "APPLICATION_ACTIVE"),
    ],
)
def test_open_work_is_never_touched(world, state, why):
    world.conn.execute("update applications set state = %s", (state,))
    world.later(10_000)
    before = world.files()
    assert world.run()["due"]["packs"] == 0 and world.files() == before
    assert world.pack(world.apps[0])["protected_by"] == why


def closed(world, app):
    job = db.scalar(world.conn, "select job_id from applications where id = %s", (app,))
    classify.override(world.conn, job, "FILTERED_OUT", "owner", "not for me")
    return job


@pytest.mark.parametrize(
    ("sql", "why"),
    [
        ("insert into manual_actions (action_key, job_id, reason, instructions, dry_run) values ('x', %s, 'CHECK_RECEIPT', 'look', true)", "WAITING_FOR_OWNER"),
        ("insert into job_leases (job_id, token_id, operator_id, dry_run, revision, expires_at) select %s, max(id), 'pc', true, 1, now() + interval '10 minutes' from api_tokens", "APPLICATION_ACTIVE"),
        ("update cv_variants set held_by = 'owner' where job_id = %s", "HELD"),
    ],
)  # fmt: skip
def test_other_reasons_to_wait(world, sql, why):
    world.conn.execute("select issue_token('pc', '{read,claim}', 1)")
    app = world.apps[0]
    job = closed(world, app)
    world.conn.execute(sql, (job,))
    world.later(10_000)
    assert world.run()["deleted"]["packs"] == 0 and world.pack(app)["protected_by"] == why


def test_rejected_simulated_replaced_and_unused_have_their_own_time(world):
    a, b, c, d = world.apps
    closed(world, a)
    world.applied(b, real=False)
    v = world.pack(c)["variant_id"]
    # a newer pack of the same job, and one that no application ever used
    world.conn.execute("""insert into cv_variants (job_id, version, profile, fact_map, content_hash, input_hash) select job_id, 2, profile, fact_map, 'x', 'x' from cv_variants where id = %s""", (v,))  # fmt: skip
    world.conn.execute("update applications set cv_variant_id = (select max(id) from cv_variants) where id = %s", (c,))
    world.conn.execute("update applications set state = 'CLOSED', cv_variant_id = null where id = %s", (d,))
    world.conn.execute("update manual_actions set resolved_at = now()")
    world.conn.commit()
    policy = {r["policy"]: r["delete_state"] for r in world.conn.execute("select * from cv_packs where files > 0")}
    assert policy == dict.fromkeys(("CANCELLED", "SIMULATED", "REPLACED", "UNUSED"), "SCHEDULED")
    seen = []
    for hours in (48, 120, 168):
        world.later(hours)
        seen.append(world.run()["due"]["by_policy"])
    assert seen == [{"replaced": 1}, {"cancelled": 1, "simulated": 1}, {"unused": 1}]
    assert world.files() == set() and {p: world.store.get(p) for p in PRIVATE} == PRIVATE


def test_a_real_application_makes_the_simulated_one_of_the_job_irrelevant(world):
    app = world.apps[0]
    world.conn.execute(
        """insert into applications (job_id, company_id, dry_run, provider, submission_mode, state, cv_variant_id, receipt_id, confirmation_source)
           select job_id, company_id, false, provider, submission_mode, 'APPLIED_CONFIRMED', cv_variant_id, 'R-7', 'PORTAL_ID' from applications where id = %s""",
        (app,),
    )
    assert world.pack(app)["protected_by"] == "ARCHIVE_PENDING"
    world.run()
    world.later(48)
    assert world.run()["deleted"]["packs"] == 1


# --- trouble while deleting ---


def test_a_store_that_fails_leaves_the_record_and_the_next_run_finishes(world, monkeypatch):
    closed(world, world.apps[0])
    closed(world, world.apps[1])
    world.later(200)
    real, calls = LocalStorage.delete, []

    def breaks(self, key):
        calls.append(key)
        if len(calls) == 3:
            raise StorageError("STORAGE_HTTP_500")
        real(self, key)

    monkeypatch.setattr(LocalStorage, "delete", breaks)
    with pytest.raises(RuntimeError, match="CLEANUP_INCOMPLETE"):
        world.run()
    states = [world.pack(a)["delete_state"] for a in world.apps[:2]]
    assert sorted(states) == ["DELETED", "DUE"]  # one pack failing stops no other
    monkeypatch.setattr(LocalStorage, "delete", real)
    assert world.run()["deleted"]["packs"] == 1
    assert [world.pack(a)["delete_state"] for a in world.apps[:2]] == ["DELETED", "DELETED"]


def test_a_store_that_only_says_it_deleted(world, monkeypatch):
    closed(world, world.apps[0])
    world.later(200)
    monkeypatch.setattr(LocalStorage, "delete", lambda *_: None)
    with pytest.raises(RuntimeError, match="CLEANUP_INCOMPLETE"):
        world.run()
    assert world.pack(world.apps[0])["delete_state"] == "DUE"


def test_two_runs_at_once_delete_once(world, settings):
    for a in world.apps:
        closed(world, a)
    world.later(200)
    gate, got = threading.Barrier(2), []

    def go():
        with db.connect(settings) as c:
            gate.wait()
            got.append(cleanup.run(c, world.real, world.store)["deleted"]["packs"])

    threads = [threading.Thread(target=go) for _ in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert (
        sum(got) == 4
        and db.scalar(world.conn, "select count(*) from audit_log where event_code = 'FILES_DELETED'") == 4
    )


def test_a_job_somebody_works_on_is_left_for_the_next_run(world, settings):
    job = closed(world, world.apps[0])
    world.later(200)
    with db.connect(settings) as other:
        other.execute("select 1 from job_postings where id = %s for update", (job,))
        assert world.run()["deleted"]["packs"] == 0
    assert world.run()["deleted"]["packs"] == 1


@pytest.mark.parametrize(
    "path", ["profile/master_v18.pdf", "backups/aky.enc", "jobs/999/v1/Other.pdf", "jobs/../profile/manifest.json"]
)
def test_only_the_own_folder_of_a_pack(world, path):
    closed(world, world.apps[0])
    v = world.pack(world.apps[0])["variant_id"]
    world.conn.execute("update cv_files set path = %s where variant_id = %s and kind = 'cv_pdf'", (path, v))
    world.later(200)
    before = world.files()
    with pytest.raises(RuntimeError, match="CLEANUP_INCOMPLETE"):
        world.run()
    assert world.files() == before and {p: world.store.get(p) for p in PRIVATE} == PRIVATE


# --- made again ---


def test_a_deleted_pack_is_made_again_byte_for_byte(world):
    app = world.apps[0]
    p = world.pack(app)
    path = db.scalar(world.conn, "select path from cv_files where variant_id = %s and kind = 'cv_pdf'", (p["variant_id"],))  # fmt: skip
    pdf = world.store.get(path)
    closed(world, app)
    world.later(200)
    world.run()
    world.conn.execute("update job_postings set description = 'the posting reads differently today'")
    assert packs.restore(world.conn, world.dry, world.store, p["variant_id"]) == "SAME_FILES"
    assert world.store.get(path) == pdf and world.pack(app)["delete_state"] == "SCHEDULED"
    assert packs.restore(world.conn, world.dry, world.store, p["variant_id"]) == "FILES_ARE_THERE"
    assert packs.check(world.conn, world.dry, world.store) == {"SAME_FILES": 4}


def test_a_pack_that_would_read_differently_is_not_passed_off_as_the_old_one(world, monkeypatch):
    v = world.pack(world.apps[0])["variant_id"]
    row = db.one(world.conn, "select * from cv_variants where id = %s", (v,))
    other = dataclasses.replace(world.dry, candidate_phone="+90 111")
    with pytest.raises(packs.PackError, match="RULES_CHANGED_SINCE"):
        packs.make_again(other, world.store, row)
    with pytest.raises(packs.PackError, match="OTHER_V18_TEXT"):
        packs.make_again(world.dry, world.store, row | {"master_sha256": "0" * 64})
    with pytest.raises(packs.PackError, match="NO_BUILD_INPUT"):
        packs.make_again(world.dry, world.store, row | {"build_input": {}})


def test_the_profile_of_that_day_is_used(world, tmp_path, monkeypatch):
    folder = tmp_path / "mine"
    shutil.copytree(ROOT / "examples/profile", folder)
    version = profile.upload(world.store, folder)["version"]
    row = db.one(world.conn, "select * from cv_variants limit 1")
    row["build_input"] |= {"profile_version": version}
    person = json.loads((folder / "career_profile.json").read_text(encoding="utf-8")) | {"name": "Somebody Else"}
    (folder / "career_profile.json").write_text(json.dumps(person), encoding="utf-8")
    monkeypatch.setenv("AKY_PROFILE_DIR", str(folder))
    monkeypatch.setenv("AKY_PROFILE_VERSION", profile.upload(world.store, folder)["version"])
    assert packs.make_again(world.dry, world.store, row)[0] == "SAME_FILES"
    world.store.put(f"profile/{version}/writing.json", b"{}", "application/json")
    with pytest.raises(profile.ProfileError, match="DAMAGED"):
        packs.make_again(world.dry, world.store, row)


def test_a_reopened_job_and_a_company_mail_get_their_files_back(world):
    app = world.apps[0]
    v = world.pack(app)["variant_id"]
    job = closed(world, app)
    world.later(200)
    world.run()
    row = tailor.build(world.conn, world.dry, tailor.load_job(world.conn, job), world.store)
    assert row["id"] == v and set(row["storage_keys"].values()) <= world.files()
    world.conn.commit()
    world.later(200)
    world.run()
    mail = outreach._attachments(world.conn, {"outreach_kind": "initial", "storage_keys": {}, "cv_variant_id": v}, world.dry, world.store)  # fmt: skip
    assert [f[1][:5] for f in mail] == [b"%PDF-", b"%PDF-"]


# --- rules, numbers, motor ---


def test_the_rules_have_a_floor(conn, monkeypatch):
    for policy, hours in (("APPLIED", 47), ("CANCELLED", 23)):
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("update cv_retention set keep_hours = %s where policy = %s", (hours, policy))
        conn.rollback()
    keep = {"keep": {"CANCELLED": {"days": 30}}}
    monkeypatch.setattr(cleanup, "config", lambda n: keep if n == "cv_retention" else config(n))
    cleanup.sync_policy(conn)
    assert db.scalar(conn, "select keep_hours from cv_retention where policy = 'CANCELLED'") == 720


def test_numbers(world):
    world.store.put("jobs/77/v1/Nobody_knows.pdf", b"12345", "application/pdf")
    closed(world, world.apps[0])
    world.later(200)
    out = world.run()
    t, s = out["totals"], out["storage"]
    assert (t["packs_made"], t["packs_stored"], t["files_stored"], t["packs_deleted"], t["files_deleted"]) == (4, 3, 12, 1, 4)  # fmt: skip
    assert s["areas"]["jobs"] == {"files": 13, "bytes": t["bytes_stored"] + 5} and s["areas"]["backups"]["bytes"] == 6
    assert (s["files_without_record"], s["records_without_file"]) == (1, 0)
    text = json.dumps([out, cleanup.status(world.conn)], default=str)
    names = [r["x"] for r in world.conn.execute("select title as x from job_postings union select legal_name from companies").fetchall()]  # fmt: skip
    assert not [n for n in [*names, "Alex", "example.invalid", "http", "jobs/"] if n in text]


def test_the_motor_has_its_switch_and_its_history(world):
    motors.switch(world.conn, "cleanup", "OFF", None, "owner")
    closed(world, world.apps[0])
    world.later(200)
    before = world.files()
    assert motors.run(world.conn, world.real, "cleanup", lambda _: world.run()) == {"skipped": "SWITCHED_OFF"}
    assert world.files() == before
    motors.switch(world.conn, "cleanup", "ON", None, "owner")
    motors.run(world.conn, world.real, "cleanup", lambda _: world.run())
    rows = world.conn.execute("select * from cleanup_history").fetchall()
    assert [r["outcome"] for r in rows] == ["OK", "SKIPPED"]
    assert rows[0]["deleted"]["files"] == 4 and rows[0]["storage"]["bytes"] > 0


def test_packs_from_before_the_rules_are_held_until_released(world):
    app = world.apps[0]
    job = closed(world, app)
    assert packs.hold(world.conn, job, True, "owner") == 1 and packs.hold(world.conn, job, True, "owner") == 0
    world.later(10_000)
    assert world.run()["due"]["packs"] == 0
    assert packs.hold(world.conn, job, False, "owner") == 1
    assert world.run()["deleted"]["packs"] == 1


def test_the_migration_holds_what_exists(world):
    for part in (
        "rollback/0015_cv_packs_in_use",
        "rollback/0014_cv_lifecycle",
        "migrations/0014_cv_lifecycle",
        "migrations/0015_cv_packs_in_use",
    ):
        world.conn.execute((ROOT / f"supabase/{part}.sql").read_text(encoding="utf-8"))
    rows = world.conn.execute("select * from cv_packs").fetchall()
    assert {r["held_by"] for r in rows} == {"MADE_BEFORE_RETENTION_RULES"} and {r["files_stored"] for r in rows} == {4}
    assert packs.check(world.conn, world.dry, world.store) == {"SAME_FILES": 4}


def test_the_hosted_store_lists_and_deletes():
    seen = []

    def answer(r: httpx.Request) -> httpx.Response:
        seen.append((r.method, r.url.path))
        if r.method == "DELETE":
            if r.url.path.endswith("gone.pdf"):
                return httpx.Response(
                    400, json={"statusCode": "404", "error": "not_found", "message": "Object not found"}
                )
            return httpx.Response(200 if r.url.path.endswith("there.pdf") else 403, json={"error": "Unauthorized"})
        at = json.loads(r.content)["prefix"]
        tree = {"": [{"name": "jobs", "id": None}], "jobs": [{"name": "1", "id": None}], "jobs/1": [{"name": "a.pdf", "id": "x", "metadata": {"size": 7}}]}  # fmt: skip
        return httpx.Response(200, json=tree[at])

    s = Settings(supabase_url="https://p.supabase.co", storage_credential="sb_secret_x")
    store = SupabaseStorage(s, httpx.Client(transport=httpx.MockTransport(answer)))
    assert store.sizes("") == {"jobs/1/a.pdf": 7}
    store.delete("jobs/1/there.pdf")
    store.delete("jobs/1/gone.pdf")
    with pytest.raises(StorageError, match="403"):
        store.delete("jobs/1/no.pdf")
    assert all("aky-private" in path for _, path in seen)


def test_no_workflow_keeps_a_document_outside_the_private_bucket():
    for p in (ROOT / ".github").rglob("*.yml"):
        assert "upload-artifact" not in p.read_text(encoding="utf-8"), p.name


def test_the_storage_test_touches_only_its_own_file(world):
    before = world.store.sizes("")
    assert set(cleanup.storage_test(world.store).values()) == {"PASS"}
    assert world.store.sizes("") == before


def test_a_lost_file_is_seen_and_made_again_for_the_archive(world):
    app = world.apps[0]
    path = db.scalar(world.conn, "select path from cv_files f join applications a on a.cv_variant_id = f.variant_id where a.id = %s and kind = 'cv_pdf'", (app,))  # fmt: skip
    world.store.delete(path)
    out = world.run()
    assert (out["totals"]["files_stored"], out["totals"]["files_missing"], out["totals"]["files_deleted"]) == (15, 1, 0)
    world.applied(app)
    assert world.run()["archive"]["verified"] == 1 and world.pack(app)["files_missing"] == 0
    assert path in world.files()
