"""The deployed bridge, asked by the operator's own client. DRY_RUN only, and it leaves the records as it found them.

It issues tokens that live one hour, never prints them and revokes them at the end. It takes a job, downloads and
checks its documents and gives the job back. It never hands in a posting, a text or a result: for those three it
sends something the bridge must refuse, which shows that path, scope and rule work without writing anything.
"""

from __future__ import annotations

import hashlib
import tempfile
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx

from operators.core import platform
from operators.core.bridge_client import BridgeError, OperatorBridgeClient
from operators.core.config import OperatorConfig, OperatorMode
from operators.core.pdf_upload import verify_v18_pack_pdfs

from ..adapters.storage import storage
from ..database import Conn, audit, one, scalar
from ..settings import Settings
from . import classify, discover, intake, submit, tailor, validate

OPERATOR = "antigravity-cloud-v4"
SCOPES = ["read", "intake", "claim", "write_jd", "pack", "result"]
NOBODY = "00000000-0000-0000-0000-000000000000"
OLD = "2026-01-01T00:00:00Z"


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _checker(results: dict[str, str]) -> Callable[[str, str, Callable[[], Any]], Any]:
    def expect(name: str, want: str, call: Callable[[], Any]) -> Any:
        """`want` is OK or the code of the refusal that is right here."""
        out: Any = None
        try:
            out, got = call(), "OK"
        except BridgeError as exc:
            got = exc.code
        except Exception as exc:  # only its type: a message can quote an answer
            got = type(exc).__name__
        results[name] = "PASS" if got == want else f"FAIL_{got}"
        return out

    return expect


def _records(conn: Conn) -> list[dict[str, Any]]:
    """What a test must not change."""
    rows = conn.execute(
        """select dry_run, state, confirmation_source, count(*) as n from applications group by 1, 2, 3 order by 1, 2, 3"""
    ).fetchall()
    return rows + [
        one(
            conn,
            """select (select count(*) from intake_inbox) as intake, (select sum(revision) from job_postings) as revisions,
                      (select count(*) from manual_actions where resolved_at is null) as open_actions""",
        )
    ]


def run(conn: Conn, url: str, client: httpx.Client | None = None, loopback: bool = False) -> dict[str, Any]:
    if scalar(conn, "select bridge_mode from automation_state") != "DRY_RUN":
        raise RuntimeError("BRIDGE_IS_NOT_IN_DRY_RUN")
    web = client or httpx.Client(timeout=30)
    results: dict[str, str] = {}
    issued: list[str] = []

    def issue(scopes: list[str]) -> str:
        token = str(scalar(conn, "select issue_token(%s, %s, 1)", (OPERATOR, scopes)))
        issued.append(token)
        conn.commit()
        return token

    def agent(token: str) -> OperatorBridgeClient:
        return OperatorBridgeClient(
            OperatorConfig(url, token, operator_id=OPERATOR, allow_insecure_loopback=loopback), client=web
        )

    expect = _checker(results)
    before = _records(conn)
    conn.commit()
    held: tuple[int, str, int] | None = None
    full = issue(SCOPES)
    try:
        # Who may come in
        r = web.get(url + "/v3/doctor")
        results["no token refused"] = "PASS" if r.status_code == 401 else f"FAIL_{r.status_code}"
        expect("unknown token refused", "TOKEN_INVALID_OR_EXPIRED", agent("aky_" + "0" * 64).doctor)
        for name, change in (
            (
                "expired token refused",
                "created_at = now() - interval '2 hours', expires_at = now() - interval '1 hour'",
            ),
            ("revoked token refused", "revoked_at = now()"),
        ):
            token = issue(["read"])
            conn.execute(f"update api_tokens set {change} where token_hash = %s".encode(), (_hash(token),))  # noqa: S608
            conn.commit()
            expect(name, "TOKEN_INVALID_OR_EXPIRED", agent(token).doctor)

        # What a small token may not do
        small = agent(issue(["read", "intake"]))
        expect("read allowed", "OK", small.status)
        for scope, call in {
            "claim": lambda: small.claim(1, 1),
            "pack": lambda: small.fetch_pack(1, NOBODY, 1, 1),
            "release": lambda: small.release(1, NOBODY, 1, reason="NOT_STARTED"),
            "jd": lambda: small.update_jd(1, NOBODY, 1, 1, source_url="https://example.com/x", observed_at=OLD, full_text="x" * 400),
            "result": lambda: small.report_result(1, NOBODY, 1, 1, outcome="CLOSED", observed_at=OLD),
        }.items():  # fmt: skip
            expect(f"{scope} without its scope refused", "SCOPE_MISSING", call)

        # The whole DRY_RUN token
        op = agent(full)
        doctor = expect("doctor", "OK", op.doctor) or {}
        same = doctor.get("operator_id") == OPERATOR and set(doctor.get("scopes", [])) == set(SCOPES)
        results["identity and scopes"] = "PASS" if same and doctor.get("mode") == "DRY_RUN" else "FAIL"
        live = OperatorBridgeClient(
            OperatorConfig(url, full, operator_id=OPERATOR, mode=OperatorMode.LIVE, allow_insecure_loopback=loopback),
            client=web,
        )
        expect("LIVE request refused", "MODE_MISMATCH", live.queue)
        expect("status", "OK", op.status)
        page = expect("queue", "OK", op.queue) or {"items": []}
        expect("intake refuses a bad address", "BAD_URL",
               lambda: op.intake(source="other", url="not-an-address", title="Test", employer="Test", observed_at=OLD))  # fmt: skip

        ready = (expect("queue READY_TO_APPLY", "OK", lambda: op.queue(limit=1, status="READY_TO_APPLY")) or page)[
            "items"
        ]
        ready = [i for i in ready if i["status"] == "READY_TO_APPLY"]
        base = {"mode": "DRY_RUN", "schema_version": "3.0"}
        if ready:
            job, revision = int(ready[0]["job_id"]), int(ready[0]["revision"])
            got = expect("claim", "OK", lambda: op.claim(job, revision))
            if got:
                held = (job, got.lease_id, got.fencing_token)
                hold = {"lease_id": got.lease_id, "fencing_token": got.fencing_token}
                expect("second claim refused", "LEASE_HELD", lambda: op.claim(job, revision))
                expect("heartbeat", "OK", lambda: op.heartbeat(job, **hold))
                pack = expect("pack", "OK", lambda: op.fetch_pack(job, got.lease_id, got.fencing_token, revision))
                if pack:
                    pdfs = {f.kind: f for f in pack.files if f.kind.endswith("_pdf")}
                    expect("documents and SHA-256", "OK",
                           lambda: verify_v18_pack_pdfs(pack, {k: op.download_pack_file(f) for k, f in pdfs.items()}))  # fmt: skip
                    real = (
                        base
                        | hold
                        | {"expected_revision": revision, "outcome": "APPLIED_CONFIRMED", "observed_at": OLD}
                    )
                    real |= {"receipt": {"id": "NOT-A-SIMULATION", "kind": "PORTAL_ID"}}
                    expect("result refuses a real receipt", "DRY_RUN_TAKES_ONLY_SIM_RECEIPTS",
                           lambda: op._request("POST", f"/v3/jobs/{job}/result", json_body=real))  # fmt: skip
                short = base | hold | {"expected_revision": revision, "source_url": "https://example.com/x",
                                       "observed_at": OLD, "full_text": "too short"}  # fmt: skip
                expect("jd refuses a short text", "TEXT_TOO_SHORT",
                       lambda: op._request("POST", f"/v3/jobs/{job}/jd", json_body=short))  # fmt: skip
                if expect("release", "OK", lambda: op.release(job, **hold, reason="STOPPED_BEFORE_SUBMIT")):
                    held = None
                expect("ended lease refused", "LEASE_LOST", lambda: op.heartbeat(job, **hold))
        else:
            results["claim, pack and release"] = "NOT_VERIFIED_NO_READY_JOB"
    finally:
        conn.rollback()
        if held:  # give the job back even if the bridge stopped answering in between
            conn.execute("update job_leases set state = 'RELEASED', closed_at = now() where id = %s", (held[1],))
        conn.execute("update api_tokens set revoked_at = now() where token_hash = any(%s) and revoked_at is null", ([_hash(t) for t in issued],))  # fmt: skip
        conn.commit()
    expect("test token dead afterwards", "TOKEN_INVALID_OR_EXPIRED", agent(full).doctor)
    results["records unchanged"] = "PASS" if _records(conn) == before else "FAIL"
    conn.commit()
    return {"operator_id": OPERATOR, "passed": sum(v == "PASS" for v in results.values()), "checks": results}


def run_auth(conn: Conn, url: str, client: httpx.Client | None = None, loopback: bool = False) -> dict[str, Any]:
    """A lasting service identity on the deployed bridge: start, renewal, limits, rotation, revocation.

    It works under its own name with its own secrets, never prints them and revokes them at the end.
    """
    if scalar(conn, "select bridge_mode from automation_state") != "DRY_RUN":
        raise RuntimeError("BRIDGE_IS_NOT_IN_DRY_RUN")
    name = "readiness-check"
    web = client or httpx.Client(timeout=30)
    results: dict[str, str] = {}

    def owner(sql: str, *args: Any) -> Any:
        out = scalar(conn, sql, (name, *args))
        conn.commit()
        return out

    def machine(secret: str) -> OperatorBridgeClient:
        """What a new cloud machine does: a fresh client that knows only the secret."""
        return OperatorBridgeClient(
            OperatorConfig(url, operator_id=name, service_secret=secret, allow_insecure_loopback=loopback), client=web
        )

    expect = _checker(results)

    def age_tokens() -> None:
        conn.execute(
            """update access_tokens set expires_at = now() - interval '1 second' where expires_at > now() and session_id in (select s.id from service_sessions s
               join service_credentials c on c.id = s.credential_id where c.operator_id = %s)""",
            (name,),
        )
        conn.commit()

    def minted() -> int:
        n = scalar(conn, """select count(*) from access_tokens t join service_sessions s on s.id = t.session_id
                            join service_credentials c on c.id = s.credential_id where c.operator_id = %s""", (name,))  # fmt: skip
        conn.commit()
        return int(n)

    before = _records(conn)
    conn.commit()
    held: str | None = None
    owner("select revoke_service(%s)")  # what an interrupted earlier test may have left
    secret = owner("select create_service(%s, %s)", ["read", "claim"])
    try:
        first, second = machine(secret), machine(secret)
        doctor = expect("new machine connects by itself", "OK", first.doctor) or {}
        good = doctor.get("operator_id") == name and doctor.get("mode") == "DRY_RUN"
        results["identity, mode and scopes"] = "PASS" if good and set(doctor["scopes"]) == {"read", "claim"} else "FAIL"
        expect("second machine at the same time", "OK", second.doctor)

        if not loopback:
            # Only the secret is given. Address and name come from the deployment file: the bridge knows the secret
            # and refuses because the file names another machine, the real one.
            alone = OperatorBridgeClient(OperatorConfig.from_env(service_secret=f" {secret}\n"), client=web)
            results["address and name from the file"] = "PASS" if alone.config.bridge_url == url else "FAIL"
            expect("secret alone reaches the bridge", "OPERATOR_MISMATCH", alone.doctor)

        bare = OperatorBridgeClient(OperatorConfig(url, secret, operator_id=name, allow_insecure_loopback=loopback), client=web)  # fmt: skip
        expect("the secret is no access token", "TOKEN_INVALID_OR_EXPIRED", bare.doctor)
        ask = {"mode": "DRY_RUN", "schema_version": "3.0", "operator_id": name}
        token = str(first._session and first._session.token())
        expect("an access token makes no tokens", "SERVICE_CREDENTIAL_INVALID",
               lambda: first._request("POST", "/v3/token", json_body=ask, bearer=token))  # fmt: skip
        expect("LIVE token refused", "MODE_MISMATCH",
               lambda: first._request("POST", "/v3/token", json_body=ask | {"mode": "LIVE"}, bearer=secret))  # fmt: skip
        expect("scope outside the identity refused", "SCOPE_MISSING",
               lambda: first.intake(source="other", url="https://example.com/x", title="Test", employer="Test", observed_at=OLD))  # fmt: skip

        items = (expect("queue", "OK", lambda: first.queue(limit=1)) or {"items": []})["items"]
        if items:
            job = int(items[0]["job_id"])
            lease = expect("claim", "OK", lambda: first.claim(job, int(items[0]["revision"])))
            if lease:
                held = lease.lease_id
                expect("another machine cannot use the lease", "LEASE_LOST",
                       lambda: second.heartbeat(job, lease.lease_id, lease.fencing_token))  # fmt: skip
                age_tokens()
                expect("expired token renewed, lease kept", "OK",
                       lambda: first.heartbeat(job, lease.lease_id, lease.fencing_token))  # fmt: skip
                if expect(
                    "release",
                    "OK",
                    lambda: first.release(job, lease.lease_id, lease.fencing_token, reason="NOT_STARTED"),
                ):
                    held = None
        else:
            results["renewal during a lease"] = "NOT_VERIFIED_NO_JOB"

        age_tokens()
        count = minted()
        with ThreadPoolExecutor(8) as pool:
            answers = [f.exception() for f in [pool.submit(first.status) for _ in range(8)]]
        results["8 renewals at once make one token"] = "PASS" if not any(answers) and minted() == count + 1 else "FAIL"

        fresh = owner("select rotate_service(%s, 1)")
        expect("rotation: new secret works", "OK", machine(fresh).doctor)
        expect("rotation: old secret works in the overlap", "OK", machine(secret).doctor)
        last = owner("select rotate_service(%s, 0)")
        expect("rotation without overlap: old secret dead", "SERVICE_CREDENTIAL_INVALID", machine(fresh).doctor)
        expect("rotation without overlap: old session dead", "SERVICE_CREDENTIAL_INVALID", first.doctor)
        alive = machine(last)
        expect("rotation without overlap: new secret works", "OK", alive.doctor)
        owner("select revoke_service(%s)")
        expect("revoked: open session dead", "SERVICE_CREDENTIAL_INVALID", alive.doctor)
        expect("revoked: new machine refused", "SERVICE_CREDENTIAL_INVALID", machine(last).doctor)
    finally:
        conn.rollback()
        if held:
            conn.execute("update job_leases set state = 'RELEASED', closed_at = now() where id = %s", (held,))
        owner("select revoke_service(%s)")
    results["records unchanged"] = "PASS" if _records(conn) == before else "FAIL"
    conn.commit()
    return {"operator_id": name, "passed": sum(v == "PASS" for v in results.values()), "checks": results}


def run_batch(conn: Conn, url: str, client: httpx.Client | None = None, loopback: bool = False) -> dict[str, Any]:
    """A batch on the deployed bridge that changes machines in the middle. No submit is announced, no result recorded.

    One finished DRY_RUN job counts as a permitted portal while the test runs and gets its own channel back at the end.
    """
    if scalar(conn, "select bridge_mode from automation_state") != "DRY_RUN":
        raise RuntimeError("BRIDGE_IS_NOT_IN_DRY_RUN")
    name = "readiness-check"
    web = client or httpx.Client(timeout=30)
    results: dict[str, str] = {}
    expect = _checker(results)

    def machine(secret: str) -> OperatorBridgeClient:
        return OperatorBridgeClient(
            OperatorConfig(url, operator_id=name, service_secret=secret, allow_insecure_loopback=loopback), client=web
        )

    before = _records(conn)
    app = conn.execute(
        """select a.id, a.channel, a.channel_reason from bridge_jobs(true) q join applications a on a.id = q.application_id
           where q.status = 'READY_TO_APPLY' order by q.score desc nulls last limit 1"""
    ).fetchone()
    scalar(conn, "select revoke_service(%s)", (name,))
    secret = scalar(conn, "select create_service(%s, %s)", (name, ["read", "claim", "pack", "result"]))
    if app:
        conn.execute("update applications set channel = 'BROWSER' where id = %s", (app["id"],))
    conn.commit()
    try:
        first, second = machine(secret), machine(secret)
        batch = expect("batch opens", "OK", lambda: first.open_batch(1)) or {"items": []}
        if not app or not batch["items"]:
            results["work inside a batch"] = "NOT_VERIFIED_NO_READY_JOB"
            return {"operator_id": name, "passed": sum(v == "PASS" for v in results.values()), "checks": results}
        number, job, revision = batch["batch_id"], int(batch["items"][0]["job_id"]), int(batch["items"][0]["revision"])
        lost = expect("claim inside the batch", "OK", lambda: first.claim(job, revision, batch_id=number))
        results["simulated and real apart"] = "PASS" if set(batch["counters"]) == {"REAL", "SIMULATED"} else "FAIL"

        again = expect("another machine goes on", "OK", lambda: second.open_batch(1)) or {}
        same = again.get("batch_id") == number and again.get("resumed") == 1
        results["same batch, same list"] = "PASS" if same else "FAIL"
        if lost:
            old = (job, lost.lease_id, lost.fencing_token)
            expect("replaced machine may not submit", "LEASE_LOST", lambda: first.submitting(*old))
        expect("replaced machine may not claim", "BATCH_NOT_YOURS", lambda: first.claim(job, revision, batch_id=number))
        lease = expect(
            "the job is free for the new machine", "OK", lambda: second.claim(job, revision, batch_id=number)
        )
        if lease:
            held = (job, lease.lease_id, lease.fencing_token)
            expect("no submit before the documents", "PACK_NOT_TAKEN", lambda: second.submitting(*held))
            pack = expect("pack", "OK", lambda: second.fetch_pack(*held, revision))
            if pack:
                pdfs = {f.kind: f for f in pack.files if f.kind.endswith("_pdf")}
                expect("documents and SHA-256", "OK",
                       lambda: verify_v18_pack_pdfs(pack, {k: second.download_pack_file(f) for k, f in pdfs.items()}))  # fmt: skip
            sim = {"id": "SIM-READINESS", "kind": "SIMULATED"}
            expect("no result without an announced submit", "SUBMITTING_NOT_ANNOUNCED",
                   lambda: second.report_result(*held, revision, outcome="APPLIED_CONFIRMED", observed_at=OLD, receipt=sim))  # fmt: skip
            expect("job given back", "OK", lambda: second.release(*held, reason="STOPPED_BEFORE_SUBMIT"))
        left = expect("pause for a quota", "OK", lambda: second.pause_batch(number, "QUOTA")) or {}
        results["the job waits in the batch"] = "PASS" if left.get("left") == 1 else "FAIL"
    finally:
        conn.rollback()
        conn.execute(
            "update job_leases set state = 'RELEASED', closed_at = now() where operator_id = %s and state = 'ACTIVE'",
            (name,),
        )
        # Tests are no motor runs and leave no batch behind that a machine could go on with.
        conn.execute(
            """update motor_runs set outcome = 'SKIPPED', code = 'READINESS_TEST', finished_at = coalesce(finished_at, now())
               where motor = 'browser' and run_ref in (select 'batch:' || id from batches where operator_id = %s)""",
            (name,),
        )
        conn.execute(
            "update batches set state = 'EXPIRED', finished_at = now() where operator_id = %s and state = 'OPEN'",
            (name,),
        )
        if app:
            conn.execute(
                "update applications set channel = %s, channel_reason = %s where id = %s",
                (app["channel"], app["channel_reason"], app["id"]),
            )
        scalar(conn, "select revoke_service(%s)", (name,))
        conn.commit()
    results["records unchanged"] = "PASS" if _records(conn) == before else "FAIL"
    conn.commit()
    return {"operator_id": name, "passed": sum(v == "PASS" for v in results.values()), "checks": results}


CHAIN_TEXT = """This is an invented posting of the engine's own readiness test. Nobody is hiring.
The Project Controls Manager leads project controls for a large industrial construction programme in Istanbul.
Responsibilities: integrated schedule in Primavera P6, cost control and budget forecasting, earned value analysis,
change and risk management, contract administration, monthly progress reporting to the client and the PMO.
Requirements: a degree in civil engineering, at least eight years of experience in project controls, planning and
cost management on construction or EPC projects, fluent English, office based work with occasional site visits."""


def run_chain(
    conn: Conn, url: str, s: Settings, client: httpx.Client | None = None, loopback: bool = False
) -> dict[str, Any]:
    """Motor B from end to end on the deployed bridge: hand in, score, V18 documents, delivery with hashes.

    The posting and its company are invented. The job is closed again and its documents are removed at the end. Nothing
    is applied for and nothing is sent.
    """
    if not s.dry_run or scalar(conn, "select bridge_mode from automation_state") != "DRY_RUN":
        raise RuntimeError("BRIDGE_IS_NOT_IN_DRY_RUN")
    if scalar(conn, "select production_clean from automation_state"):
        raise RuntimeError(
            "NO_TEST_POSTINGS_IN_PRODUCTION"
        )  # the chain test invents a posting; run it on a test database
    name = "readiness-check"
    mark = uuid.uuid4().hex[:8]
    web = client or httpx.Client(timeout=30)
    results: dict[str, str] = {}
    expect = _checker(results)
    token = str(scalar(conn, "select issue_token(%s, %s, 1)", (name, ["read", "intake", "pack"])))
    conn.commit()
    agent = OperatorBridgeClient(
        OperatorConfig(url, token, operator_id=name, allow_insecure_loopback=loopback), client=web
    )
    posting = {"source": "company_site", "external_id": f"readiness-{mark}", "employer": f"Readiness Check {mark}",
               "title": "Project Controls Manager", "location": "Istanbul, Türkiye", "url": f"https://example.com/jobs/{mark}",
               "full_text": CHAIN_TEXT, "requirements": "Primavera P6, earned value, cost control", "language": "en",
               "assessment": "readiness test", "application_channel": "MANUAL", "observed_at": OLD}  # fmt: skip
    job: int | None = None
    store = storage(s)

    def state() -> str:
        return next((i["state"] for i in agent.flow() if i["external_id"] == posting["external_id"]), "ABSENT")

    seen: list[str] = []
    asked_run = ""
    try:
        answer = expect("batch intake", "OK", lambda: agent.intake_batch([posting], f"chain-{mark}")) or {}
        asked_run = str(answer.get("run", ""))
        results["posting accepted"] = (
            "PASS" if [r["state"] for r in answer.get("items", [])] == ["ACCEPTED"] else "FAIL"
        )
        seen.append(state())
        intake.drain(conn)
        seen.append(state())
        classify.run(conn)
        row = conn.execute(
            """select j.id, j.status from intake_inbox i join job_postings j on j.id = i.job_id
               where i.details->>'external_id' = %s""",
            (posting["external_id"],),
        ).fetchone()
        conn.commit()
        results["engine scored it as eligible"] = "PASS" if row and row["status"] == "SHORTLISTED" else "FAIL"
        job = int(row["id"]) if row else None  # closed at the end, whatever the score said
        if row and job and row["status"] == "SHORTLISTED":
            seen.append(state())
            asked = expect("documents asked", "OK", lambda: agent.request_documents([job])) or {}
            results["request queued"] = (
                "PASS" if [i["result"] for i in asked.get("items", [])] == ["QUEUED"] else "FAIL"
            )
            seen.append(state())
            tailor.run(conn, s)
            submit.hand_out(conn, s)
            conn.commit()
            seen.append(state())
            with tempfile.TemporaryDirectory(prefix="aky-chain-") as folder:
                out = platform.deliver(agent, [job], Path(folder))
                files = sorted(p.suffix for p in Path(folder).rglob("*") if p.suffix in (".pdf", ".docx"))
            results["four documents, hashes match"] = (
                "PASS" if files == [".docx", ".docx", ".pdf", ".pdf"] and not out["failed"] else "FAIL"
            )
            master = scalar(conn, "select master_sha256 from cv_variants where job_id = %s and passed", (job,))
            results["made from V18"] = "PASS" if master == validate.master_hash() else "FAIL"
        results["stops before applying"] = (
            "PASS" if seen and seen[-1] in ("MANUAL_HANDOFF", "APPLICATION_READY") else "FAIL"
        )
    finally:
        conn.rollback()
        conn.execute("update api_tokens set revoked_at = now() where token_hash = %s", (_hash(token),))
        if job:
            conn.execute("update job_postings set status = 'CLOSED' where id = %s", (job,))
            discover.end_applications(conn, job)
            audit(conn, "job_postings", job, "READINESS_TEST_CLOSED")
            for f in conn.execute(
                """select f.variant_id, f.kind, f.path from cv_files f join cv_variants v on v.id = f.variant_id
                   where v.job_id = %s and f.deleted_at is null""",
                (job,),
            ).fetchall():
                store.delete(f["path"])
                conn.execute(
                    "update cv_files set deleted_at = now() where variant_id = %s and kind = %s",
                    (f["variant_id"], f["kind"]),
                )
            conn.execute("update cv_variants set files_deleted_at = now() where job_id = %s", (job,))
        conn.commit()
    real = scalar(conn, "select count(*) from applications where not dry_run and state = 'APPLIED_CONFIRMED'")
    conn.commit()
    return {"operator_id": name, "passed": sum(v == "PASS" for v in results.values()), "checks": results,
            "states": list(dict.fromkeys(seen)), "engine_run": asked_run, "real_applications": int(real)}  # fmt: skip


def counters(conn: Conn) -> dict[str, Any]:
    """Simulated and real records side by side. Counts and codes only."""

    def rows(sql: str) -> list[dict[str, Any]]:
        return conn.execute(sql.encode()).fetchall()

    return {
        "applications": rows("""select dry_run, state, confirmation_source, count(*) as n from applications group by 1,2,3 order by 1,2,3"""),
        "mixed": one(conn, """select
            count(*) filter (where dry_run and state = 'APPLIED_CONFIRMED' and (confirmation_source <> 'SIMULATED' or upper(left(receipt_id, 4)) <> 'SIM-')) as real_receipt_in_dry_run,
            count(*) filter (where not dry_run and (confirmation_source = 'SIMULATED' or upper(left(receipt_id, 4)) = 'SIM-')) as simulated_receipt_in_live
            from applications"""),
        "applications_real_and_simulated": rows("select * from application_counters order by world"),
        "batches": rows("""select b.operator_id, b.state, count(distinct b.id) as batches, coalesce(sum(b.resumed) filter (where i.position = 1), 0)::int as resumed, i.outcome, count(i.job_id) as jobs
            from batches b left join batch_items i on i.batch_id = b.id group by b.operator_id, b.state, i.outcome order by 1, 2, 5"""),
        "submissions": rows("select action, dry_run, state, count(*) as n from outbox group by 1,2,3 order by 1,2,3"),
        "outreach": rows("select dry_run, state, count(*) filter (where sent_at is not null) as sent, count(*) as n from outreach group by 1,2 order by 1,2"),
        "bridge_mode": scalar(conn, "select bridge_mode from automation_state"),
        "bridge_view_dry_run": rows("select status, count(*) as n from bridge_jobs(true) group by 1 order by 1"),
        "bridge_view_live": rows("select status, count(*) as n from bridge_jobs(false) group by 1 order by 1"),
        "leases": rows("select operator_id, dry_run, state, count(*) as n from job_leases group by 1,2,3 order by 1,2,3"),
        "tokens": rows("""select operator_id, mode, array_to_string(scopes, ',') as scopes, count(*) as issued,
            count(*) filter (where revoked_at is null and expires_at > now()) as alive, max(expires_at)::text as last_expiry from api_tokens group by 1,2,3 order by 1"""),
        "services": rows("""select a.operator_id, a.mode, array_to_string(a.scopes, ',') as scopes,
            (select count(*) from service_credentials c where c.operator_id = a.operator_id and (c.valid_until is null or c.valid_until > now())) as live_secrets,
            (select max(c.last_used_at)::text from service_credentials c where c.operator_id = a.operator_id) as last_used,
            (select count(*) from service_sessions s join service_credentials c on c.id = s.credential_id where c.operator_id = a.operator_id) as sessions
            from service_accounts a order by 1"""),
        "bridge_calls": rows("""select actor, event_code, coalesce(safe_metadata->>'outcome', safe_metadata->>'code', '') as detail, count(*) as n, max(occurred_at)::text as last
            from audit_log where event_code like 'BRIDGE_%' or event_code like 'TOKEN_%' or event_code like 'SERVICE_%' group by 1,2,3 order by 1,2,3"""),
    }  # fmt: skip
