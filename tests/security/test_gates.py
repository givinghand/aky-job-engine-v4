import dataclasses
import re
from pathlib import Path

import demo
import psycopg
import pytest
import yaml

from aky_job_engine import database as db
from aky_job_engine.adapters.gmail import FakeMail, Gmail, mailer
from aky_job_engine.adapters.portal import support
from aky_job_engine.pipelines import classify, outreach, submit, tailor
from aky_job_engine.security import policy
from aky_job_engine.security.crypto import CryptoError, email_hash, encrypt
from aky_job_engine.security.policy import can_send
from aky_job_engine.settings import config
from aky_job_engine.state.idempotency import DefiniteFailure
from aky_job_engine.state.transitions import APPLICATION, OUTREACH, IllegalTransition, transition

ROOT = Path(__file__).resolve().parents[2]
KEY = "a2V5LWZvci10ZXN0cy1vbmx5LTAxMjM0NTY3ODkwMTI="  # not a secret, gitleaks:allow


def prepared(conn, settings):
    demo.collect(conn)
    classify.run(conn)
    tailor.run(conn, settings)
    submit.run(conn, settings)
    demo.owner_applies(conn)
    outreach.prepare(conn, settings)
    return db.one(conn, "select * from outreach order by id limit 1")


def test_no_mail_without_a_confirmed_application(conn, settings):
    o = prepared(conn, settings)
    conn.execute(
        "update applications set state = 'CLOSED' where id = %s",
        (o["application_id"],),
    )
    mail = FakeMail()
    outreach.send(conn, settings, mail)
    assert not any(f":{o['application_id']}:" in k for k in mail.sent)
    with pytest.raises(psycopg.errors.RaiseException, match="WITHOUT_CONFIRMED"):
        conn.execute("update outreach set state = 'OUTREACH_SENT' where id = %s", (o["id"],))
    conn.rollback()


def test_database_refuses_mislabelled_rows(conn, settings):
    o = prepared(conn, settings)
    conn.execute(
        "update applications set state = 'APPLIED_CONFIRMED', receipt_id = 'SIM-1', confirmation_source = 'SIMULATED' where id = %s",
        (o["application_id"],),
    )
    bad = [
        "update applications set receipt_id = null where id = %s",
        "update applications set confirmation_source = 'PORTAL_ID' where id = %s",
        "update applications set dry_run = false where id = %s",
    ]
    for sql in bad:
        conn.commit()
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(sql, (o["application_id"],))
        conn.rollback()


def live_row(conn, settings):
    """A live, fully approved case. Each test then breaks exactly one condition."""
    live = dataclasses.replace(settings, dry_run=False, outreach_enabled=True, auto_scope=True, data_key=KEY)
    demo.collect(conn)
    classify.run(conn)
    job = db.one(conn, "select * from job_postings where external_id = 'a1'")
    app = db.one(
        conn,
        """insert into applications (job_id, company_id, dry_run, provider, submission_mode, state, receipt_id, confirmation_source, submitted_at)
        values (%s,%s,false,'lever','MANUAL_ONLY','APPLIED_CONFIRMED','R1','PORTAL_ID', now()) returning id""",
        (job["id"], job["company_id"]),
    )
    contact = db.one(
        conn,
        """insert into contacts (company_id, work_email_encrypted, email_hash, confidence, verification_status, source, role)
        values (%s,%s,%s,0.95,'VERIFIED','t','Recruiter') returning id""",
        (job["company_id"], encrypt("hr@example.com", live), email_hash("hr@example.com")),
    )
    o = db.one(
        conn,
        """insert into outreach (application_id, contact_id, dry_run, subject, body_encrypted, template_hash)
        values (%s,%s,false,'s',%s,'h') returning id""",
        (app["id"], contact["id"], encrypt("b", live)),
    )
    conn.execute("""insert into approved_scope (kind, role_families, countries, max_per_day, approved_by, note, expires_at)
        values ('outreach', '{CONTRACTS_COMMERCIAL}', '{TR}', 1, 'test', 't', now() + interval '1 day')""")
    conn.commit()
    return live, o["id"]


def verdict(conn, s, oid):
    return can_send(conn, s, db.one(conn, outreach.JOIN + "where o.id = %s", (oid,)))


def test_every_live_condition_is_needed(conn, settings, monkeypatch):
    # the readiness of a hosted project has its own tests (test_safeguards); here each single condition is tried
    monkeypatch.setattr(policy, "live_blockers", lambda *_: [])
    live, oid = live_row(conn, settings)
    assert verdict(conn, live, oid).allowed
    for change, reason in (({"outreach_enabled": False}, "OUTREACH_DISABLED"), ({"auto_scope": False}, "NO_APPROVED_SCOPE"),
                           ({"kill_switch": True}, "KILL_SWITCH"), ({"dry_run": True}, "DRY_RUN_MISMATCH")):  # fmt: skip
        assert reason in verdict(conn, dataclasses.replace(live, **change), oid).reasons
    broken = {
        "KILL_SWITCH": "update automation_state set global_state = 'STOPPED'",
        "NO_APPROVED_SCOPE": "update approved_scope set expires_at = now() - interval '1 minute'",
        "CONTACT_NOT_VERIFIED": "update contacts set verification_status = 'UNVERIFIED'",
        "LOW_CONFIDENCE": "update contacts set confidence = 0.5",
        "SUPPRESSED": "insert into suppressions select email_hash, 'OPT_OUT' from contacts",
        "APPLICATION_NOT_CONFIRMED": "update applications set state = 'MANUAL_ONLY'",
        "APPLIED_BY_EMAIL_ALREADY": "update applications set confirmation_source = 'EMAIL_SENT'",
        "COMPANY_REFUSES_CV_BY_EMAIL": "insert into company_registry (catalog_id, name, priority, record, record_hash, match_key, email_policy) values ('T', 'Demo', 'P1', '{}', '', 'demo', 'NO_CV_BY_EMAIL')",
        "DAILY_LIMIT": "insert into outreach (application_id, contact_id, outreach_kind, dry_run, subject, body_encrypted, template_hash, sent_at) select application_id, contact_id, 'followup', false, 's', 'b', 'h', now() from outreach",
    }
    for reason, sql in broken.items():
        conn.execute(sql)
        assert reason in verdict(conn, live, oid).reasons, reason
        conn.rollback()


def test_dry_run_false_alone_sends_nothing(conn, settings):
    live, oid = live_row(conn, settings)
    only = dataclasses.replace(live, outreach_enabled=False, auto_scope=False)

    class Spy(FakeMail):
        def send(self, *a, **k):
            raise AssertionError("sent")

    assert outreach.send(conn, only, Spy()) == {"sent": 0, "blocked": 1, "uncertain": 0}


def test_dry_run_cannot_hold_a_real_transport_or_address(conn, settings):
    assert isinstance(mailer(settings), FakeMail)
    with pytest.raises(RuntimeError):
        outreach.send(conn, settings, Gmail())
    with pytest.raises(DefiniteFailure):
        FakeMail().send("person@example.com", "s", "b", "k")


def test_live_needs_its_own_encryption_key(settings):
    with pytest.raises(CryptoError):
        encrypt("x", dataclasses.replace(settings, dry_run=False))


def test_no_portal_is_automatic_even_if_configured(monkeypatch):
    assert all(support(p) != "API_SUPPORTED" for p in config("policy")["portal_support"])
    monkeypatch.setitem(config("policy")["portal_support"], "lever", {"class": "API_SUPPORTED"})
    assert support("lever") == "MANUAL_ONLY"
    assert support("something-new") == "UNSUPPORTED"


def test_illegal_transitions(conn, settings):
    assert (
        "APPLIED_CONFIRMED" not in APPLICATION["SUBMITTING"] | APPLICATION["SUBMIT_READY"] | APPLICATION["MANUAL_ONLY"]
    )
    assert "OUTREACH_SENT" not in OUTREACH["OUTREACH_READY"]
    o = prepared(conn, settings)
    with pytest.raises(IllegalTransition):
        transition(conn, "outreach", o["id"], "OUTREACH_SENT")


def test_row_level_security_and_narrow_roles(conn, settings):
    prepared(conn, settings)
    conn.commit()
    off = conn.execute("select tablename from pg_tables where schemaname = 'aky' and not rowsecurity").fetchall()
    assert off == []
    conn.execute("create role anon_test nologin")
    denied = [("anon_test", "select 1 from aky.job_postings"), ("aky_ingest", "select 1 from aky.contacts"),
              ("aky_ingest", "select 1 from aky.candidate_facts"), ("aky_generate", "select 1 from aky.outreach"),
              ("aky_send", "insert into aky.approved_scope (kind, role_families, countries, max_per_day, approved_by, note, expires_at) values ('outreach','{}','{}',1,'x','x',now())"),
              ("aky_send", "update aky.automation_state set global_state = 'RUNNING'")]  # fmt: skip
    conn.commit()
    try:
        for role, sql in denied:
            conn.execute(f"set local role {role}")
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(sql)
            conn.rollback()
        conn.execute("set local role aky_ingest")
        assert db.scalar(conn, "select count(*) from aky.job_postings") == 9
        conn.rollback()
    finally:
        conn.execute("drop role anon_test")
        conn.commit()


def test_audit_log_is_append_only(conn):
    db.audit(conn, "x", 1, "Y")
    for sql in ("delete from audit_log", "update audit_log set actor = 'z'"):
        conn.commit()
        with pytest.raises(psycopg.errors.RaiseException):
            conn.execute(sql)
        conn.rollback()


def test_workflows_are_pinned_and_least_privilege():
    files = sorted((ROOT / ".github/workflows").glob("*.yml"))
    assert len(files) == 11
    for f in files:
        text = f.read_text()
        w = yaml.safe_load(text)
        on = w[True]
        assert not {"pull_request_target", "workflow_run", "issue_comment", "issues"} & set(on), f.name
        assert w["permissions"] == {"contents": "read"}, f.name
        more = {"pages": "write", "id-token": "write"}  # only the job that publishes the empty dashboard page has this
        for job in w["jobs"].values():
            assert job.get("permissions") in ((None, more) if f.name == "dashboard.yml" else (None,)), f.name
        assert "self-hosted" not in text and "secrets: inherit" not in text
        assert "upload-artifact" not in text and ("upload-pages" not in text or f.name == "dashboard.yml"), (
            "files of a public run can be downloaded by anyone"
        )
        assert not re.search(r"^\s+\w+: \$\{\{ inputs\.(text|title|company|url|id|value)", text, re.M), (
            "env is printed in the log"
        )
        if f.name == "dashboard.yml":  # publishes merged code only
            assert set(on) == {"workflow_dispatch", "push"} and on["push"]["branches"] == ["main"]
            assert w["jobs"]["build"]["if"] == "github.ref == 'refs/heads/main'"
            assert set(re.findall(r"secrets\.(\w+)", text)) == {"DATABASE_URL", "SUPABASE_PUBLISHABLE_KEY"}
            ordinary = False
        else:
            ordinary = True
        if ordinary and {"pull_request", "push"} & set(
            on
        ):  # what an outside contribution can start holds no credential
            assert "secrets." not in text and "vars." not in text, f.name
        if ordinary and "secrets." in text:
            assert set(on) <= {"schedule", "workflow_dispatch"}, f.name
        for used in re.findall(r"uses: (\S+)", text):
            assert used.startswith("./") or re.search(r"@[0-9a-f]{40}$", used), used
        for script in re.findall(r"run: \|?(.*?)(?=\n {6}- |\Z)", text, re.S):
            assert not re.search(r"\$\{\{\s*(github\.event|inputs)", script), f.name
    discover = (ROOT / ".github/workflows/discover.yml").read_text()
    assert not re.search(r"secrets\.(GMAIL|LLM|HUNTER|TODOIST|CANDIDATE)", discover)
    assert "HUNTER_API_KEY" not in (ROOT / ".github/workflows/process.yml").read_text()


def test_hosted_database_is_untouched_until_the_owner_approves(monkeypatch):
    from aky_job_engine.settings import ROOT, Settings, config

    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setitem(config("hosted_database"), "approved", False)
    assert Settings().supabase_url == ""
    monkeypatch.setitem(config("hosted_database"), "approved", True)
    monkeypatch.setitem(config("hosted_database"), "storage_approved", False)
    assert Settings().supabase_url == ""
    monkeypatch.setitem(config("hosted_database"), "storage_approved", True)
    assert Settings().supabase_url == "https://example.supabase.co"
    monkeypatch.delenv("SUPABASE_URL")
    monkeypatch.setenv(
        "DATABASE_URL", "postgresql://postgres.abcdefghijklmnopqrst:x@h.pooler.supabase.com:5432/postgres"
    )
    assert Settings().supabase_url == "https://abcdefghijklmnopqrst.supabase.co"
    action = (ROOT / ".github/actions/setup-engine/action.yml").read_text()
    hosted = action.index("steps.pick.outputs.target == 'hosted'")
    assert action.index("cli migrate") > hosted  # no migration before the gate
    assert "grep -qx 'approved: true' config/hosted_database.yaml" in action


@pytest.mark.parametrize(
    ("url", "code"),
    [
        ("postgresql://postgres.ref:[YOUR-PASSWORD]@h.pooler.supabase.com:5432/postgres", "PASSWORD_PLACEHOLDER_LEFT"),
        ("postgresql://postgres.ref:[abc]@h.pooler.supabase.com:5432/postgres", "PASSWORD_PLACEHOLDER_LEFT"),
        ("postgresql://postgres.ref@h.pooler.supabase.com:5432/postgres", "PASSWORD_MISSING"),
        ("postgresql://postgres:abc@db.ref.supabase.co:5432/postgres", "DIRECT_ADDRESS_NEEDS_SESSION_POOLER"),
        ("postgresql://postgres:abc@h.pooler.supabase.com:5432/postgres", "PROJECT_REF_MISSING_IN_USER"),
        ("just a password", "ADDRESS_NOT_READABLE"),
    ],
)
def test_connection_check_names_the_mistake_without_the_address(url, code):
    from aky_job_engine.database import reachable
    from aky_job_engine.settings import Settings

    assert reachable(Settings(database_url=url)) == code


@pytest.mark.parametrize(
    ("typed", "password"),
    [
        ("abc", "abc"),
        ("[abc]", "abc"),
        ("a@b/c#1", "a@b/c#1"),
        ("[a@b:c]", "a@b:c"),
        ("a%40b", "a@b"),
        ("100%", "100%"),
    ],
)
def test_password_typed_into_the_template_is_understood(monkeypatch, typed, password):
    from psycopg.conninfo import conninfo_to_dict

    from aky_job_engine.settings import Settings

    monkeypatch.setenv("DATABASE_URL", "postgresql://postgres.ref:" + typed + "@h:5432/postgres")
    parts = conninfo_to_dict(Settings().database_url)
    assert (parts["password"], parts["host"], parts["port"]) == (password, "h", "5432")


def test_keys_can_be_generated_or_typed_but_not_short(settings, monkeypatch):
    from aky_job_engine.security.crypto import decrypt

    s = dataclasses.replace(settings, data_key="a-long-random-password-of-forty-chars-000")
    assert decrypt(encrypt("person@example.com", s), s) == "person@example.com"
    with pytest.raises(CryptoError, match="TOO_SHORT"):
        encrypt("x", dataclasses.replace(settings, data_key="short"))
