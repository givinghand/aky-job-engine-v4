"""Modular authentication adapter framework & security-gate compliance for AKY V4.

Policy rules (docs/V4_CLOUD_FIRST_IMPLEMENTATION.md & docs/PROVIDER_MATRIX.md):
- Separate dashboard owner Auth, operator Bridge tokens, and external portal auth.
- Restricted platforms (LinkedIn, Indeed, Kariyer.net, Glassdoor) ALWAYS resolve to
  ``MANUAL_HANDOFF``: no automated login, scraping, submission, cookie replay, or stealth.
- Permitted platforms use only documented OAuth2 or documented session/API auth.
- Session expiry produces ``AUTH_REQUIRED``, halts ONLY the affected platform, emits a
  deduplicated single owner notification, and allows unrelated platforms/jobs to continue.
- CAPTCHA, MFA, 2FA, bot checks, access denial, or unsupported auth stop immediately
  without attempting any bypass.
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from urllib.parse import urlparse


class AuthStatus(StrEnum):
    AUTHENTICATED = "AUTHENTICATED"
    AUTH_REQUIRED = "AUTH_REQUIRED"
    MANUAL_HANDOFF = "MANUAL_HANDOFF"
    BLOCKED_SECURITY_GATE = "BLOCKED_SECURITY_GATE"
    UNSUPPORTED_PLATFORM = "UNSUPPORTED_PLATFORM"


class SecurityGateKind(StrEnum):
    NONE = "NONE"
    CAPTCHA = "CAPTCHA"
    MFA = "MFA"
    ACCESS_DENIED = "ACCESS_DENIED"
    UNSUPPORTED_AUTH = "UNSUPPORTED_AUTH"
    ACCOUNT_RESTRICTED = "ACCOUNT_RESTRICTED"
    RATE_LIMITED = "RATE_LIMITED"
    MAINTENANCE = "MAINTENANCE"


class PlatformPolicy(StrEnum):
    PERMITTED_OAUTH = "PERMITTED_OAUTH"
    PERMITTED_SESSION = "PERMITTED_SESSION"
    RESTRICTED_MANUAL_ONLY = "RESTRICTED_MANUAL_ONLY"
    PERMITTED_PUBLIC_FORM = "PERMITTED_PUBLIC_FORM"


RESTRICTED_PLATFORMS = frozenset({"linkedin", "indeed", "kariyer.net", "glassdoor"})
RESTRICTED_HOST_FRAGMENTS = ("linkedin.com", "indeed.com", "kariyer.net", "glassdoor.com")

_CAPTCHA_RE = re.compile(
    r"(recaptcha|hcaptcha|turnstile|datadome|arkoselabs|verify you are human|captcha|cf-challenge)",
    re.IGNORECASE,
)
_MFA_RE = re.compile(
    r"(two[- ]factor|2fa|multi[- ]factor|mfa|one[- ]time (code|password)|verification code|authenticator app|otp)",
    re.IGNORECASE,
)
_UNSUPPORTED_AUTH_RE = re.compile(
    r"(webauthn|passkey|hardware security key|smart card|unsupported auth)",
    re.IGNORECASE,
)
_ACCOUNT_RESTRICTED_RE = re.compile(
    r"(account (is |has been )?(restricted|suspended|locked|disabled|blocked)|"
    r"unusual activity detected|hesabınız (kısıtlandı|askıya alındı))",
    re.IGNORECASE,
)
_MAINTENANCE_RE = re.compile(
    r"(scheduled maintenance|temporarily unavailable|under maintenance|bakım çalışması)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class AuthResult:
    """Outcome of checking or acquiring authentication for a single platform."""

    platform: str
    status: AuthStatus
    reason: str
    gate: SecurityGateKind = SecurityGateKind.NONE
    headers: dict[str, str] = field(default_factory=dict, repr=False)
    expires_at: datetime | None = None
    notify_owner: bool = False

    @property
    def can_proceed(self) -> bool:
        return self.status is AuthStatus.AUTHENTICATED


def detect_security_gate(
    *,
    status_code: int = 200,
    body_text: str = "",
    headers: dict[str, str] | None = None,
) -> tuple[AuthStatus, SecurityGateKind, str]:
    """Inspect a portal response for security gates or expired sessions. Never bypasses."""
    hdrs = {k.lower(): v for k, v in (headers or {}).items()}
    combined = f"{body_text}\n{' '.join(hdrs.values())}"

    if _ACCOUNT_RESTRICTED_RE.search(combined):
        return AuthStatus.BLOCKED_SECURITY_GATE, SecurityGateKind.ACCOUNT_RESTRICTED, "ACCOUNT_RESTRICTED_STOP"
    if _CAPTCHA_RE.search(combined):
        return AuthStatus.BLOCKED_SECURITY_GATE, SecurityGateKind.CAPTCHA, "CAPTCHA_DETECTED_STOP"
    if _MFA_RE.search(combined):
        return AuthStatus.BLOCKED_SECURITY_GATE, SecurityGateKind.MFA, "MFA_REQUIRED_STOP"
    if _UNSUPPORTED_AUTH_RE.search(combined):
        return AuthStatus.BLOCKED_SECURITY_GATE, SecurityGateKind.UNSUPPORTED_AUTH, "UNSUPPORTED_AUTH_STOP"
    if status_code == 429:
        return AuthStatus.BLOCKED_SECURITY_GATE, SecurityGateKind.RATE_LIMITED, "RATE_LIMITED_429_STOP"
    if status_code == 503 or _MAINTENANCE_RE.search(combined):
        return AuthStatus.BLOCKED_SECURITY_GATE, SecurityGateKind.MAINTENANCE, "MAINTENANCE_STOP"
    if status_code == 401 or "session expired" in body_text.lower() or "token expired" in body_text.lower():
        return AuthStatus.AUTH_REQUIRED, SecurityGateKind.NONE, "SESSION_OR_TOKEN_EXPIRED"
    if status_code == 403:
        return AuthStatus.BLOCKED_SECURITY_GATE, SecurityGateKind.ACCESS_DENIED, "ACCESS_DENIED_403_STOP"
    return AuthStatus.AUTHENTICATED, SecurityGateKind.NONE, "OK"


def is_restricted_url(url: str) -> bool:
    """Return True if a URL belongs to a restricted platform requiring manual handoff."""
    host = (urlparse(url).hostname or "").lower()
    return any(host == frag or host.endswith("." + frag) for frag in RESTRICTED_HOST_FRAGMENTS)


class AuthAdapter(ABC):
    """Base contract for platform-specific authentication adapters."""

    platform: str
    policy: PlatformPolicy

    @abstractmethod
    def authenticate(self, *, now: datetime | None = None) -> AuthResult:
        """Return current authentication state without ever bypassing security controls."""


class RestrictedPlatformAdapter(AuthAdapter):
    """Enforces manual handoff for platforms without permitted automated auth/submission."""

    policy = PlatformPolicy.RESTRICTED_MANUAL_ONLY

    def __init__(self, platform: str) -> None:
        self.platform = platform.lower()

    def authenticate(self, *, now: datetime | None = None) -> AuthResult:
        del now
        return AuthResult(
            platform=self.platform,
            status=AuthStatus.MANUAL_HANDOFF,
            reason="RESTRICTED_PLATFORM_MANUAL_HANDOFF",
            notify_owner=False,
        )


class PublicFormAdapter(AuthAdapter):
    """A form without a login, on a portal that the engine's channel list permits."""

    policy = PlatformPolicy.PERMITTED_PUBLIC_FORM

    def __init__(self, platform: str) -> None:
        self.platform = platform.lower()

    def authenticate(self, *, now: datetime | None = None) -> AuthResult:
        del now
        return AuthResult(platform=self.platform, status=AuthStatus.AUTHENTICATED, reason="NO_LOGIN_NEEDED")


@dataclass
class OAuth2TokenState:
    access_token: str = field(repr=False)
    expires_at: datetime
    scopes: tuple[str, ...] = ()
    revoked: bool = False


class OAuth2TokenAdapter(AuthAdapter):
    """Documented OAuth2 bearer adapter for explicitly permitted platforms.

    Accepts an optional ``refresh_fn`` backed by an approved secret store; if the token is
    missing, revoked, expired, or refresh fails, returns ``AUTH_REQUIRED`` instead of retrying.
    """

    policy = PlatformPolicy.PERMITTED_OAUTH

    def __init__(
        self,
        platform: str,
        *,
        token_state: OAuth2TokenState | None = None,
        required_scopes: tuple[str, ...] = (),
        refresh_fn: Callable[[], OAuth2TokenState | None] | None = None,
    ) -> None:
        self.platform = platform.lower()
        self._state = token_state
        self._required_scopes = frozenset(required_scopes)
        self._refresh_fn = refresh_fn

    def authenticate(self, *, now: datetime | None = None) -> AuthResult:
        current = now or datetime.now(UTC)
        state = self._state
        if state is None or state.revoked or not state.access_token:
            return AuthResult(
                platform=self.platform,
                status=AuthStatus.AUTH_REQUIRED,
                reason="OAUTH_TOKEN_MISSING_OR_REVOKED",
                notify_owner=True,
            )

        if state.expires_at <= current:
            if self._refresh_fn is not None:
                refreshed = self._refresh_fn()
                if refreshed is not None and not refreshed.revoked and refreshed.expires_at > current:
                    self._state = refreshed
                    state = refreshed
                else:
                    return AuthResult(
                        platform=self.platform,
                        status=AuthStatus.AUTH_REQUIRED,
                        reason="OAUTH_TOKEN_EXPIRED",
                        notify_owner=True,
                    )
            else:
                return AuthResult(
                    platform=self.platform,
                    status=AuthStatus.AUTH_REQUIRED,
                    reason="OAUTH_TOKEN_EXPIRED",
                    notify_owner=True,
                )

        if self._required_scopes and not self._required_scopes.issubset(set(state.scopes)):
            return AuthResult(
                platform=self.platform,
                status=AuthStatus.AUTH_REQUIRED,
                reason="OAUTH_SCOPE_MISSING",
                notify_owner=True,
            )

        return AuthResult(
            platform=self.platform,
            status=AuthStatus.AUTHENTICATED,
            reason="OAUTH_VALID",
            headers={"Authorization": f"Bearer {state.access_token}"},
            expires_at=state.expires_at,
        )


@dataclass
class SessionCredentialState:
    session_token: str = field(repr=False)
    expires_at: datetime
    header_name: str = "X-Session-Token"
    expired_flag: bool = False


class SessionTokenAdapter(AuthAdapter):
    """Documented session/API token adapter for explicitly permitted test/partner portals."""

    policy = PlatformPolicy.PERMITTED_SESSION

    def __init__(self, platform: str, *, state: SessionCredentialState | None = None) -> None:
        self.platform = platform.lower()
        self._state = state

    def authenticate(self, *, now: datetime | None = None) -> AuthResult:
        current = now or datetime.now(UTC)
        state = self._state
        if state is None or state.expired_flag or not state.session_token or state.expires_at <= current:
            return AuthResult(
                platform=self.platform,
                status=AuthStatus.AUTH_REQUIRED,
                reason="SESSION_EXPIRED",
                notify_owner=True,
            )
        return AuthResult(
            platform=self.platform,
            status=AuthStatus.AUTHENTICATED,
            reason="SESSION_VALID",
            headers={state.header_name: state.session_token},
            expires_at=state.expires_at,
        )


@dataclass(frozen=True)
class OwnerAuthNotice:
    """Safe, non-PII owner notification emitted at most once per halted platform per run."""

    platform: str
    status: AuthStatus
    gate: SecurityGateKind
    reason: str
    recorded_at: str


class AuthRegistry:
    """Coordinates modular auth adapters with per-platform fault isolation."""

    def __init__(self) -> None:
        self._adapters: dict[str, AuthAdapter] = {
            name: RestrictedPlatformAdapter(name) for name in sorted(RESTRICTED_PLATFORMS)
        }
        self._halted_platforms: dict[str, AuthResult] = {}
        self._owner_notices: list[OwnerAuthNotice] = []
        self._notified_platforms: set[str] = set()

    def register(self, adapter: AuthAdapter) -> None:
        key = adapter.platform.lower()
        if key in RESTRICTED_PLATFORMS and not isinstance(adapter, RestrictedPlatformAdapter):
            raise ValueError(f"Platform {key!r} is restricted to MANUAL_HANDOFF and cannot use automated auth")
        self._adapters[key] = adapter

    def permit_public_form(self, platform: str) -> None:
        """Leaves an adapter that is already there alone, and never touches a restricted platform."""
        if platform.lower() not in self._adapters:
            self.register(PublicFormAdapter(platform))

    @property
    def halted_platforms(self) -> dict[str, AuthResult]:
        return dict(self._halted_platforms)

    @property
    def owner_notices(self) -> tuple[OwnerAuthNotice, ...]:
        return tuple(self._owner_notices)

    def resume_platform(self, platform: str) -> bool:
        """Clear a halted state after verified owner intervention (never bypasses restricted platforms)."""
        key = platform.lower()
        if key in RESTRICTED_PLATFORMS:
            return False
        was_halted = key in self._halted_platforms
        self._halted_platforms.pop(key, None)
        self._notified_platforms.discard(key)
        return was_halted

    def _record_halt(self, result: AuthResult) -> AuthResult:
        key = result.platform.lower()
        self._halted_platforms[key] = result
        if result.notify_owner and key not in self._notified_platforms:
            self._notified_platforms.add(key)
            self._owner_notices.append(
                OwnerAuthNotice(
                    platform=key,
                    status=result.status,
                    gate=result.gate,
                    reason=result.reason,
                    recorded_at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                )
            )
        return result

    def resolve(self, platform: str, *, target_url: str = "", now: datetime | None = None) -> AuthResult:
        """Resolve authentication for a platform; halted platforms never retry repeatedly."""
        key = platform.lower()
        if target_url and is_restricted_url(target_url):
            return AuthResult(
                platform=key,
                status=AuthStatus.MANUAL_HANDOFF,
                reason="RESTRICTED_URL_MANUAL_HANDOFF",
            )
        if key in self._halted_platforms:
            cached = self._halted_platforms[key]
            return AuthResult(
                platform=key,
                status=cached.status,
                reason=f"PLATFORM_HALTED:{cached.reason}",
                gate=cached.gate,
                notify_owner=False,
            )
        adapter = self._adapters.get(key)
        if adapter is None:
            return AuthResult(
                platform=key,
                status=AuthStatus.UNSUPPORTED_PLATFORM,
                reason="NO_PERMITTED_ADAPTER",
            )
        result = adapter.authenticate(now=now)
        if result.status in {AuthStatus.AUTH_REQUIRED, AuthStatus.BLOCKED_SECURITY_GATE}:
            return self._record_halt(result)
        return result

    def record_runtime_gate(
        self,
        platform: str,
        *,
        status_code: int,
        body_text: str = "",
        headers: dict[str, str] | None = None,
    ) -> AuthResult:
        """Inspect a live portal response; halt ONLY this platform if a gate/expiry is hit."""
        key = platform.lower()
        auth_status, gate, reason = detect_security_gate(
            status_code=status_code,
            body_text=body_text,
            headers=headers,
        )
        result = AuthResult(
            platform=key,
            status=auth_status,
            reason=reason,
            gate=gate,
            notify_owner=auth_status in {AuthStatus.AUTH_REQUIRED, AuthStatus.BLOCKED_SECURITY_GATE},
        )
        if auth_status in {AuthStatus.AUTH_REQUIRED, AuthStatus.BLOCKED_SECURITY_GATE}:
            return self._record_halt(result)
        return result
