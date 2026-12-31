"""Fetching and renewing access tokens without a person, without a network."""

from __future__ import annotations

import json
import threading

import httpx
import pytest

from operators.core.bridge_client import BridgeAuthError, OperatorBridgeClient
from operators.core.config import OperatorConfig, OperatorMode
from operators.core.session import Grant, ServiceSession

SECRET = "aky_" + "0" * 64
URL = "https://example.supabase.co/functions/v1/quick-responder"
SESSION = "11111111-2222-3333-4444-555555555555"


class Bridge:
    """Enough of /v3/token and /v3/status to see what the client sends."""

    def __init__(self) -> None:
        self.minted, self.valid, self.seen, self.dead = 0, "", [], False

    def __call__(self, r: httpx.Request) -> httpx.Response:
        bearer = r.headers["authorization"].removeprefix("Bearer ")
        body = json.loads(r.content) if r.content else {}
        path = r.url.path.split("quick-responder")[1]
        self.seen.append((path, body, r.headers.get("idempotency-key")))
        head = {"x-schema-version": "3.0"}
        if path == "/v3/token":
            if self.dead or bearer != SECRET:
                return httpx.Response(401, json={"error": "SERVICE_CREDENTIAL_INVALID"}, headers=head)
            if body.get("session_id") not in (None, SESSION):
                return httpx.Response(409, json={"error": "SESSION_ENDED"}, headers=head)
            self.minted += 1
            self.valid = f"token-{self.minted}"
            return httpx.Response(200, json={"access_token": self.valid, "expires_in": 1800, "session_id": SESSION,
                                             "operator_id": "cloud-op", "mode": "DRY_RUN"}, headers=head)  # fmt: skip
        assert bearer != SECRET, "the secret went to another path"
        if self.dead or bearer != self.valid:
            return httpx.Response(401, json={"error": "TOKEN_INVALID_OR_EXPIRED"}, headers=head)
        return httpx.Response(200, json={"mode": "DRY_RUN"}, headers=head)


def client(bridge, **more):
    cfg = OperatorConfig(URL, operator_id="cloud-op", service_secret=SECRET, **more)
    return OperatorBridgeClient(
        cfg, client=httpx.Client(transport=httpx.MockTransport(bridge)), sleep_fn=lambda _s: None
    )


def test_a_new_machine_needs_only_the_secret(monkeypatch):
    for name in ("AKY_BRIDGE_TOKEN", "AKY_MODE", "AKY_OPERATOR_MODE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AKY_BRIDGE_URL", URL)
    monkeypatch.setenv("AKY_SERVICE_SECRET", SECRET)
    monkeypatch.setenv("AKY_OPERATOR_ID", "cloud-op")
    cfg = OperatorConfig.from_env()
    cfg.validate()
    assert SECRET not in repr(cfg) + json.dumps(cfg.safe_summary())
    bridge = Bridge()
    c = OperatorBridgeClient(cfg, client=httpx.Client(transport=httpx.MockTransport(bridge)))
    assert c.status() == c.status() == {"mode": "DRY_RUN"}
    assert bridge.minted == 1


def test_a_refused_token_is_renewed_once_with_the_same_request():
    bridge = Bridge()
    c = client(bridge)
    c.status()
    bridge.valid = "gone"
    c.intake(source="other", url="https://e.example/1", title="T", employer="E", observed_at="2026-12-31T00:00:00Z")
    sent = [s for s in bridge.seen if s[0] == "/v3/intake"]
    assert len(sent) == 2 and sent[0] == sent[1] and sent[0][2]
    assert bridge.seen[-2][1]["session_id"] == SESSION


def test_a_revoked_identity_stops_instead_of_looping():
    bridge = Bridge()
    c = client(bridge)
    c.status()
    bridge.dead = True
    before = len(bridge.seen)
    with pytest.raises(BridgeAuthError) as e:
        c.status()
    assert e.value.code == "SERVICE_CREDENTIAL_INVALID" and len(bridge.seen) - before == 2
    assert SECRET not in str(e.value)


def test_the_next_command_keeps_the_session_and_a_dead_one_is_replaced(tmp_path):
    bridge, file = Bridge(), tmp_path / "s"
    client(bridge, session_file=file).status()
    assert file.read_text() == SESSION
    client(bridge, session_file=file).status()
    assert bridge.seen[-2][1]["session_id"] == SESSION
    file.write_text(SESSION.replace("1", "9"))
    client(bridge, session_file=file).status()
    assert file.read_text() == SESSION
    file.write_text("../../nonsense")
    client(bridge, session_file=file).status()
    assert "session_id" not in bridge.seen[-2][1]


def test_renewal_before_the_end_and_one_for_many_threads():
    now, asked = [0.0], []

    def fetch(session):
        asked.append(session)
        return Grant(f"t{len(asked)}", 1800, SESSION)

    s = ServiceSession(fetch, clock=lambda: now[0])
    assert s.token() == "t1"
    now[0] = 1499
    assert s.token() == "t1"
    now[0] = 1501
    got: list[str] = []
    threads = [threading.Thread(target=lambda: got.append(s.token())) for _ in range(12)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert set(got) == {"t2"} and asked == [None, SESSION]
    [s.renew("t2") for _ in range(5)]  # five callers were refused with the same token
    assert len(asked) == 3


def test_a_service_identity_refuses_live():
    with pytest.raises(ValueError, match="DRY_RUN only"):
        OperatorConfig(URL, operator_id="cloud-op", service_secret=SECRET, mode=OperatorMode.LIVE).validate()
    with pytest.raises(ValueError, match="AKY_SERVICE_SECRET"):
        OperatorConfig(URL).validate()
