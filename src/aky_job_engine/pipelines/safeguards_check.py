"""The installed database functions, tried with invented records inside one transaction that is always rolled back.

Platform pause and resume, the handoff codes, the owner's four panel actions, the central answer bank and the channel
lookup run exactly as a caller would meet them. Nothing of it stays: no record, no task, no mail, nothing is sent.
Returns check names and codes only.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

import psycopg

from ..database import Conn, one, scalar

HOST = "safeguards-check.example.com"
TEXT = "Invented posting for a check of the installed functions. " * 10
CODES = (
    "EXTERNAL_ATS_REDIRECT",
    "ASSESSMENT_OR_VIDEO_REQUIRED",
    "JOB_FORM_MISMATCH",
    "FORM_CHANGED",
    "UNSUPPORTED_FILE_FORMAT",
)
MARK = "invented-answer-7f3a"  # must never come back through the bridge
QUESTION = "What is your notice period? (safeguards check)"


class _Check:
    def __init__(self, conn: Conn) -> None:
        self.conn, self.results = conn, dict[str, str]()
        self.seen: list[Any] = []

    def expect(self, name: str, ok: Any, seen: Any = "") -> None:
        self.results[name] = "PASS" if ok else f"FAIL {seen}".strip()

    def bridge(self, token: str, method: str, path: str, **fields: Any) -> tuple[int, dict[str, Any]]:
        body = {"mode": "DRY_RUN", "schema_version": "3.0"} | fields
        query, body = (body, {}) if method == "GET" else ({}, body)
        out = scalar(
            self.conn,
            "select bridge(%s,%s,%s,%s,%s,%s)",
            (token, method, path, json.dumps(query), json.dumps(body), uuid.uuid4().hex),
        )
        self.seen.append(out["body"])
        return int(out["status"]), out["body"]


def _job(conn: Conn, company: int, name: str, url: str, duplicate_of: int | None = None) -> int:
    return int(
        scalar(
            conn,
            """insert into job_postings (company_id, source_id, external_id, url, apply_url, canonical_hash, title, description,
                 description_hash, location, status, duplicate_of)
               values (%s, 'safeguards-check', %s, %s, %s, %s, %s, %s, 'check', 'Nowhere', %s, %s) returning id""",
            (
                company,
                name,
                url,
                url,
                name,
                "Safeguards Check Role",
                TEXT,
                "DUPLICATE" if duplicate_of else "SHORTLISTED",
                duplicate_of,
            ),
        )
    )


def _ready_job(conn: Conn, company: int, name: str) -> tuple[int, int]:
    job = _job(conn, company, name, f"https://{name}.{HOST}/jobs/1")
    conn.execute(
        """insert into job_scores (job_id, model_version, description_hash, total_score, dimensions)
           values (%s, 'check', 'check', 100, '{}')""",
        (job,),
    )
    files = {k: f"jobs/{job}/v1/check_{k}.{k.rsplit('_', 1)[-1]}" for k in ("cv_pdf", "cover_letter_pdf")}
    cv = scalar(
        conn,
        """insert into cv_variants (job_id, profile, fact_map, storage_keys, file_hashes, content_hash, input_hash, passed, job_revision)
           values (%s, 'check', '{}', %s, %s, 'check', %s, true, (select revision from job_postings where id = %s)) returning id""",
        (job, json.dumps(files), json.dumps(dict.fromkeys(files, "0" * 64)), name, job),
    )
    app = scalar(
        conn,
        """insert into applications (job_id, company_id, dry_run, cv_variant_id, provider, submission_mode, state, channel, channel_reason)
           values (%s, %s, true, %s, 'manual', 'MANUAL_ONLY', 'MANUAL_ONLY', 'BROWSER', 'CHECK') returning id""",
        (job, company, cv),
    )
    return job, int(app)


def _owner_session(conn: Conn) -> bool:
    """An invented signed-in owner, so that `public.aky_owner` itself can be asked. Rolled back with everything else."""
    user, session = str(uuid.uuid4()), str(uuid.uuid4())
    email = f"{user}@example.invalid"
    try:
        with conn.transaction():
            conn.execute(
                """insert into dashboard_users (email_hash, user_id)
                   values (encode(sha256(convert_to(%s, 'UTF8')), 'hex'), %s)""",
                (email, user),
            )
            conn.execute("insert into auth.users (id, email) values (%s, %s)", (user, email))
            conn.execute("insert into auth.sessions (id, user_id) values (%s, %s)", (session, user))
    except psycopg.Error:
        return False
    claims = json.dumps({"role": "authenticated", "sub": user, "session_id": session})
    conn.execute("select set_config('request.jwt.claims', %s, true)", (claims,))
    return True


def run(conn: Conn) -> dict[str, Any]:
    conn.commit()
    try:
        return _run(conn)
    finally:
        conn.rollback()


def _run(conn: Conn) -> dict[str, Any]:
    if scalar(conn, "select bridge_mode from automation_state") != "DRY_RUN":
        raise RuntimeError("BRIDGE_IS_NOT_IN_DRY_RUN")
    c = _Check(conn)
    conn.execute("update automation_state set global_state = 'RUNNING'")
    conn.execute("update motors set requested = 'ON', max_per_run = null where name = 'browser'")
    conn.execute(
        "insert into sources (id, type, base_url) values ('safeguards-check', 'manual', %s)", (f"https://{HOST}",)
    )
    company = int(
        scalar(
            conn,
            "insert into companies (legal_name, name_key) values ('Safeguards Check Ltd', 'safeguards check ltd') returning id",
        )
    )
    names = ("wall", "ask", "unsure", *(f"code{i}" for i in range(len(CODES))))
    jobs = {n: _ready_job(conn, company, n) for n in names}
    _job(conn, company, "wall-li", "https://www.linkedin.com/jobs/view/999999999901", duplicate_of=jobs["wall"][0])
    conn.execute(
        "insert into answer_keys (key, state) values ('notice_period', 'ASK_OWNER') on conflict (key) do update set state = 'ASK_OWNER'"
    )
    conn.execute("delete from answer_bank where key = 'notice_period'")
    token = scalar(conn, "select issue_token('safeguards-check', '{read,claim,pack,result}', 1)")
    signed_in = _owner_session(conn)

    def owner(action: str, **args: Any) -> dict[str, Any]:
        if signed_in:
            sql = "select public.aky_owner(%s, %s, %s)"
            request = None if action == "list" else str(uuid.uuid4())
            params: tuple[Any, ...] = (action, json.dumps(args | {"confirm": True}), request)
        elif action == "list":
            sql, params = "select owner_list()", ()
        else:
            sql, params = "select owner_write(%s, %s)", (action, json.dumps(args))
        return dict(scalar(conn, sql, params))

    def app(name: str) -> dict[str, Any]:
        return one(conn, "select state, channel, channel_reason from applications where id = %s", (jobs[name][1],))

    # channels from the records of one opportunity
    status, seen = c.bridge(token, "GET", f"/v3/jobs/{jobs['wall'][0]}/channels")
    offered = {x["channel_key"] for x in seen.get("channels", [])}
    c.expect("channels_from_records", status == 200 and offered == {"linkedin", f"company:wall.{HOST}"}, seen)

    status, batch = c.bridge(token, "POST", "/v3/batches", operator_id="safeguards-check", max_jobs=50)
    items = {int(i["job_id"]): i for i in batch.get("items", [])}
    c.expect("batch_opens", status == 200 and all(j in items for j, _ in jobs.values()), batch.get("error", status))
    if not all(j in items for j, _ in jobs.values()):
        return _summary(c)

    def take(name: str) -> tuple[int, dict[str, Any]]:
        job = jobs[name][0]
        revision = int(items[job]["revision"])
        status, lease = c.bridge(
            token,
            "POST",
            f"/v3/jobs/{job}/claim",
            expected_revision=revision,
            operator_id="safeguards-check",
            batch_id=batch["batch_id"],
        )
        held = {"lease_id": lease.get("lease_id"), "fencing_token": lease.get("fencing_token")}
        pack_status, _ = c.bridge(token, "GET", f"/v3/jobs/{job}/pack", expected_revision=revision, **held)
        c.expect(f"claim_and_pack_{name}", status == 200 and pack_status == 200, (status, pack_status))
        return job, held

    # a wall pauses one platform, in the DRY_RUN world only
    wall = f"company:wall.{HOST}"
    job, held = take("wall")
    c.bridge(token, "POST", f"/v3/jobs/{job}/handoff", code="LOGIN_REQUIRED", **held)
    status, _ = c.bridge(token, "POST", "/v3/platforms/status", platform=wall, status="AUTH_REQUIRED")
    c.expect("platform_paused", status == 200 and not scalar(conn, "select platform_open(%s, true)", (wall,)))
    c.expect(
        "live_world_untouched",
        scalar(conn, "select platform_open(%s, false)", (wall,))
        and not scalar(
            conn, "select count(*) from platform_health_worlds where platform = %s and not dry_run", (wall,)
        ),
    )
    listed = owner("list")
    c.expect("panel_shows_pause", wall in {p["platform"] for p in listed["platforms"]})
    c.expect("panel_shows_missing_answer", "notice_period" in listed["missing_answers"])
    resumed = owner("platform_ready", platform=wall)
    c.expect(
        "platform_resumed",
        resumed["state"] == "HEALTHY" and app("wall")["channel_reason"] == "RESUMED_AFTER_INTERVENTION",
        app("wall")["channel_reason"],
    )

    # the detailed handoff codes, and the owner asking for a new look
    for i, code in enumerate(CODES):
        job, held = take(f"code{i}")
        status, out = c.bridge(token, "POST", f"/v3/jobs/{job}/handoff", code=code, **held)
        c.expect(f"handoff_{code}", status == 200 and app(f"code{i}")["channel_reason"] == f"GATE_{code}", out)
    again = owner("requeue", id=jobs["code0"][1])
    c.expect("panel_requeue", again["state"] == "QUEUED_AGAIN" and app("code0")["channel"] == "BROWSER", again)

    # a form question; the answer goes into the central bank and only its name comes back
    job, held = take("ask")
    asked = [{"question": QUESTION, "key": "notice_period"}]
    c.bridge(token, "POST", f"/v3/jobs/{job}/handoff", code="UNKNOWN_QUESTION", questions=asked, **held)
    question = scalar(conn, "select id from form_questions where application_id = %s", (jobs["ask"][1],))
    saved = owner("answer_question", id=question, answer=MARK)
    c.expect("panel_answer", saved["state"] == "QUEUED_AGAIN", saved)
    c.expect(
        "answer_in_central_bank",
        scalar(conn, "select value from answer_bank where key = 'notice_period'") == MARK
        and scalar(conn, "select state from answer_keys where key = 'notice_period'") == "APPROVED",
    )

    # an unclear result: nobody sends again, the owner says what happened
    job, held = take("unsure")
    c.bridge(token, "POST", f"/v3/jobs/{job}/submitting", **held)
    c.bridge(token, "POST", f"/v3/jobs/{job}/release", reason="UNCERTAIN", **held)
    row = scalar(
        conn,
        "select id from submissions where application_id = %s and state = 'RECONCILIATION_REQUIRED'",
        (jobs["unsure"][1],),
    )
    c.expect("uncertain_recorded", row)
    if row:
        done = owner("reconcile", id=row, verdict="SENT", receipt="SIM-SAFEGUARDS")
        c.expect(
            "panel_reconcile", done["state"] == "CONFIRMED" and app("unsure")["state"] == "APPLIED_CONFIRMED", done
        )

    # the next list carries names of answers, never their text
    status, later = c.bridge(token, "POST", "/v3/batches", operator_id="safeguards-check", max_jobs=50)
    c.expect("operator_gets_names_only", status == 200 and MARK not in json.dumps(c.seen), status)

    if signed_in:
        conn.execute("select set_config('request.jwt.claims', '', true)")
        try:
            with conn.transaction():
                scalar(conn, "select public.aky_owner('list')")
            c.expect("panel_refuses_strangers", False, "ANSWERED")
        except psycopg.Error:
            c.expect("panel_refuses_strangers", True)
    return _summary(c) | {"panel_function": "aky_owner" if signed_in else "inner functions only"}


def _summary(c: _Check) -> dict[str, Any]:
    return {
        "passed": sum(v == "PASS" for v in c.results.values()),
        "failed": [k for k, v in c.results.items() if v != "PASS"],
        "checks": c.results,
        "kept": "nothing: rolled back",
    }
