"""The deployed bridge, asked by the operator's own client. DRY_RUN only, and it leaves the records as it found them.

It issues tokens that live one hour, never prints them and revokes them at the end. It takes a job, downloads and
checks its documents and gives the job back. It never hands in a posting, a text or a result: for those three it
sends something the bridge must refuse, which shows that path, scope and rule work without writing anything.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx

from operators.core.bridge_client import BridgeError, OperatorBridgeClient
from operators.core.config import OperatorConfig, OperatorMode
from operators.core.pdf_upload import verify_v18_pack_pdfs

from ..database import Conn, one, scalar

OPERATOR = "antigravity-cloud-v4"
SCOPES = ["read", "intake", "claim", "write_jd", "pack", "result"]
NOBODY = "00000000-0000-0000-0000-000000000000"
OLD = "2026-01-01T00:00:00Z"


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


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
        return out if got == "OK" else None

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

    def expect(what: str, want: str, call: Callable[[], Any]) -> Any:
        out: Any = None
        try:
            out, got = call(), "OK"
        except BridgeError as exc:
            got = exc.code
        except Exception as exc:  # only its type: a message can quote an answer
            got = type(exc).__name__
        results[what] = "PASS" if got == want else f"FAIL_{got}"
        return out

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
