"""Modular authentication adapter, token expiry, security-gate stop, and fault-isolation tests."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from operators.core.auth import (
    AuthRegistry,
    AuthStatus,
    OAuth2TokenAdapter,
    OAuth2TokenState,
    SecurityGateKind,
    SessionCredentialState,
    SessionTokenAdapter,
    detect_security_gate,
)


@pytest.mark.parametrize(
    ("platform", "url"),
    [
        ("linkedin", "https://www.linkedin.com/jobs/view/123456"),
        ("indeed", "https://tr.indeed.com/viewjob?jk=abc"),
        ("kariyer.net", "https://www.kariyer.net/is-ilani/test-123"),
        ("glassdoor", "https://www.glassdoor.com/job-listing/test"),
    ],
)
def test_restricted_platforms_always_require_manual_handoff(platform, url):
    registry = AuthRegistry()
    res = registry.resolve(platform, target_url=url)
    assert res.status is AuthStatus.MANUAL_HANDOFF
    assert not res.can_proceed

    with pytest.raises(ValueError, match="MANUAL_HANDOFF"):
        registry.register(OAuth2TokenAdapter(platform))


def test_oauth2_valid_expired_and_refresh_behavior():
    now = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)
    valid_adapter = OAuth2TokenAdapter(
        "permitted_portal",
        token_state=OAuth2TokenState(
            access_token="oauth-test-valid",
            expires_at=now + timedelta(hours=1),
            scopes=("jobs:read", "apply:dry"),
        ),
        required_scopes=("jobs:read",),
    )
    ok = valid_adapter.authenticate(now=now)
    assert ok.can_proceed and ok.status is AuthStatus.AUTHENTICATED
    assert ok.headers["Authorization"] == "Bearer oauth-test-valid"

    # Expired without refresh -> AUTH_REQUIRED + owner notification
    expired_adapter = OAuth2TokenAdapter(
        "permitted_portal",
        token_state=OAuth2TokenState(access_token="old", expires_at=now - timedelta(minutes=5)),
    )
    expired = expired_adapter.authenticate(now=now)
    assert expired.status is AuthStatus.AUTH_REQUIRED and expired.notify_owner is True

    # Expired with refresh hook -> refreshes cleanly
    refreshed_adapter = OAuth2TokenAdapter(
        "permitted_portal",
        token_state=OAuth2TokenState(access_token="old", expires_at=now - timedelta(minutes=5)),
        refresh_fn=lambda: OAuth2TokenState(access_token="fresh-token", expires_at=now + timedelta(hours=1)),
    )
    refreshed = refreshed_adapter.authenticate(now=now)
    assert refreshed.can_proceed and refreshed.headers["Authorization"] == "Bearer fresh-token"


@pytest.mark.parametrize(
    ("status_code", "body", "expected_status", "expected_gate"),
    [
        (403, "Please solve reCAPTCHA to continue", AuthStatus.BLOCKED_SECURITY_GATE, SecurityGateKind.CAPTCHA),
        (200, "Cloudflare Turnstile verify you are human", AuthStatus.BLOCKED_SECURITY_GATE, SecurityGateKind.CAPTCHA),
        (
            401,
            "Enter your 2FA authenticator app verification code",
            AuthStatus.BLOCKED_SECURITY_GATE,
            SecurityGateKind.MFA,
        ),
        (
            401,
            "Passkey WebAuthn hardware security key required",
            AuthStatus.BLOCKED_SECURITY_GATE,
            SecurityGateKind.UNSUPPORTED_AUTH,
        ),
        (403, "Forbidden by policy", AuthStatus.BLOCKED_SECURITY_GATE, SecurityGateKind.ACCESS_DENIED),
        (401, "session expired please login again", AuthStatus.AUTH_REQUIRED, SecurityGateKind.NONE),
    ],
)
def test_security_gates_stop_without_bypass(status_code, body, expected_status, expected_gate):
    auth_status, gate, _reason = detect_security_gate(status_code=status_code, body_text=body)
    assert auth_status is expected_status
    assert gate is expected_gate


def test_platform_auth_failure_halts_only_affected_platform_and_notifies_once():
    now = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)
    registry = AuthRegistry()
    registry.register(
        SessionTokenAdapter(
            "portal_a",
            state=SessionCredentialState(session_token="expired", expires_at=now - timedelta(minutes=1)),
        )
    )
    registry.register(
        SessionTokenAdapter(
            "portal_b",
            state=SessionCredentialState(session_token="active", expires_at=now + timedelta(hours=1)),
        )
    )

    first_a = registry.resolve("portal_a", now=now)
    second_a = registry.resolve("portal_a", now=now)
    first_b = registry.resolve("portal_b", now=now)

    assert first_a.status is AuthStatus.AUTH_REQUIRED
    assert second_a.status is AuthStatus.AUTH_REQUIRED and second_a.reason.startswith("PLATFORM_HALTED:")
    assert len(registry.owner_notices) == 1  # single deduplicated owner notice
    assert registry.owner_notices[0].platform == "portal_a"
    assert first_b.can_proceed  # unrelated platform continues normally
