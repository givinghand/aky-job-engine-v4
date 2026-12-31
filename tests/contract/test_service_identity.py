"""The lasting identity of a machine, against the SQL that decides everything."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest
from psycopg.errors import CheckViolation, InsufficientPrivilege, RaiseException

from aky_job_engine import database as db

ASK = {"mode": "DRY_RUN", "schema_version": "3.0", "operator_id": "cloud"}


def bridge(conn, token, path="/v3/doctor", body=None, query=None, method=None):
    method = method or ("GET" if body is None else "POST")
    out = db.scalar(conn, "select bridge(%s,%s,%s,%s,%s,null)", (token, method, path, json.dumps(query or {}), json.dumps(body or {})))  # fmt: skip
    conn.commit()
    return out["status"], out["body"]


def mint(conn, secret, **change):
    return bridge(conn, secret, "/v3/token", ASK | change)


@pytest.fixture
def secret(conn):
    out = db.scalar(conn, "select create_service('cloud')")
    conn.commit()
    return out


def test_only_hashes_are_stored(conn, secret):
    token = mint(conn, secret)[1]["access_token"]
    for table in ("service_accounts", "service_credentials", "service_sessions", "access_tokens", "api_tokens", "audit_log"):  # fmt: skip
        text = db.scalar(conn, f"select coalesce(string_agg(t::text, ' '), '') from {table} t")
        assert secret not in text and token not in text


def test_the_secret_opens_one_path_and_a_token_does_not_open_that_one(conn, secret):
    token = mint(conn, secret)[1]["access_token"]
    assert bridge(conn, token)[0] == 200
    assert bridge(conn, secret) == (401, {"error": "TOKEN_INVALID_OR_EXPIRED"})
    assert mint(conn, token) == (401, {"error": "SERVICE_CREDENTIAL_INVALID"})
    assert mint(conn, "aky_" + "0" * 64) == (401, {"error": "SERVICE_CREDENTIAL_INVALID"})


def test_the_inner_name_of_a_session_is_no_token(conn, secret):
    session = mint(conn, secret)[1]["session_id"]
    assert bridge(conn, f"session:{session}")[0] == 401
    assert bridge(conn, None)[0] == 401


def test_a_renewal_keeps_the_session_and_the_earlier_token(conn, secret):
    one = mint(conn, secret)[1]
    two = mint(conn, secret, session_id=one["session_id"])[1]
    assert two["session_id"] == one["session_id"] and two["access_token"] != one["access_token"]
    assert bridge(conn, one["access_token"])[0] == bridge(conn, two["access_token"])[0] == 200
    assert mint(conn, secret)[1]["session_id"] != one["session_id"]


def test_an_access_token_ends_after_thirty_minutes_and_a_session_after_a_day(conn, secret):
    grant = mint(conn, secret)[1]
    left = "select extract(epoch from {} - now()) from {}"
    assert 1790 < db.scalar(conn, left.format("expires_at", "access_tokens")) <= 1800
    assert db.scalar(conn, "select extract(epoch from expires_at - created_at) / 3600 from api_tokens") == 24
    conn.execute("update access_tokens set expires_at = now() - interval '1 second'")
    assert bridge(conn, grant["access_token"])[0] == 401
    conn.execute("update api_tokens set expires_at = now()")
    assert mint(conn, secret, session_id=grant["session_id"]) == (409, {"error": "SESSION_ENDED"})
    assert mint(conn, secret, session_id="nonsense") == (409, {"error": "SESSION_ENDED"})
    assert mint(conn, secret)[0] == 200


def test_a_session_belongs_to_one_identity(conn, secret):
    other = db.scalar(conn, "select create_service('other')")
    session = mint(conn, other, operator_id="other")[1]["session_id"]
    assert mint(conn, secret, session_id=session) == (409, {"error": "SESSION_ENDED"})
    assert mint(conn, secret, operator_id="other") == (403, {"error": "OPERATOR_MISMATCH"})


def test_live_is_out_of_reach(conn, secret):
    token = mint(conn, secret)[1]["access_token"]
    assert mint(conn, secret, mode="LIVE") == (403, {"error": "MODE_MISMATCH"})
    assert bridge(conn, token, "/v3/queue", query={"mode": "LIVE"}) == (403, {"error": "MODE_MISMATCH"})
    with pytest.raises(CheckViolation):
        conn.execute("update service_accounts set mode = 'LIVE'")
    conn.rollback()
    # the owner turns the bridge to LIVE: the identity gains nothing, it stops
    conn.execute("update automation_state set bridge_mode = 'LIVE'")
    assert bridge(conn, token) == mint(conn, secret) == mint(conn, secret, mode="LIVE") == (403, {"error": "MODE_MISMATCH"})  # fmt: skip


def test_scopes_are_those_of_the_identity(conn):
    small = db.scalar(conn, "select create_service('cloud', '{read}')")
    grant = mint(conn, small)[1]
    assert grant["scopes"] == ["read"] == bridge(conn, grant["access_token"])[1]["scopes"]
    assert bridge(conn, grant["access_token"], "/v3/intake", ASK) == (403, {"error": "SCOPE_MISSING"})
    with pytest.raises(CheckViolation):
        conn.execute("select create_service('admin', '{read,admin}')")
    conn.rollback()


def test_rotation_with_and_without_overlap(conn, secret):
    session = mint(conn, secret)[1]
    new = db.scalar(conn, "select rotate_service('cloud', 24)")
    assert mint(conn, secret)[0] == mint(conn, new)[0] == 200
    moved = mint(conn, new, session_id=session["session_id"])[1]  # the session goes over to the new secret
    last = db.scalar(conn, "select rotate_service('cloud', 0)")
    conn.commit()
    assert mint(conn, secret)[0] == mint(conn, new)[0] == bridge(conn, moved["access_token"])[0] == 401
    assert mint(conn, last)[0] == 200


def test_revocation_is_immediate_and_the_name_can_be_used_again(conn, secret):
    token = mint(conn, secret)[1]["access_token"]
    assert db.scalar(conn, "select revoke_service('cloud')") == 1
    conn.commit()
    assert bridge(conn, token)[0] == mint(conn, secret)[0] == 401
    with pytest.raises(RaiseException, match="NO_SUCH_SERVICE"):
        conn.execute("select rotate_service('cloud')")
    conn.rollback()
    again = db.scalar(conn, "select create_service('cloud')")
    assert mint(conn, again)[0] == 200 and bridge(conn, token)[0] == 401
    with pytest.raises(RaiseException, match="SERVICE_EXISTS"):
        conn.execute("select create_service('cloud')")
    conn.rollback()


def test_many_machines_at_once(conn, secret, settings):
    def start(_):
        with psycopg.connect(settings.database_url, options="-c search_path=aky") as c:
            return c.execute("select bridge(%s,'POST','/v3/token','{}',%s,null)", (secret, json.dumps(ASK))).fetchone()[
                0
            ]

    with ThreadPoolExecutor(10) as pool:
        answers = list(pool.map(start, range(20)))
    assert {a["status"] for a in answers} == {200}
    assert len({a["body"]["access_token"] for a in answers}) == len({a["body"]["session_id"] for a in answers}) == 20


def test_a_runaway_machine_is_slowed_down(conn, secret):
    codes = [mint(conn, secret)[0] for _ in range(61)]
    assert codes == [200] * 60 + [429]


def test_tokens_issued_by_hand_still_work(conn):
    token = db.scalar(conn, "select issue_token('pc', '{read}', 1)")
    assert bridge(conn, token)[0] == 200


def test_the_http_role_reaches_none_of_it(conn, secret):
    conn.execute("set role aky_bridge")
    conn.commit()
    assert mint(conn, secret)[0] == 200
    for sql in ("select create_service('x')", "select rotate_service('cloud')", "select revoke_service('cloud')",
                "select service_token('', '{}')", "select 1 from service_credentials", "select 1 from access_tokens"):  # fmt: skip
        with pytest.raises(InsufficientPrivilege):
            conn.execute(
                "select aky." + sql.removeprefix("select ") if "(" in sql else sql.replace("from ", "from aky.")
            )
        conn.rollback()
    conn.execute("reset role")
    conn.commit()
