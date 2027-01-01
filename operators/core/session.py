"""Access tokens of a lasting service identity: fetched when needed, renewed before they end, kept in memory only.

A new cloud machine starts with nothing but AKY_SERVICE_SECRET. The first request fetches an access token. One session
spans all renewals, so a lease taken with one token is still held with the next.
"""

from __future__ import annotations

import os
import re
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

SESSION_ID_RE = re.compile(r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
RENEW_BEFORE_SECONDS = 300.0


@dataclass(frozen=True)
class Grant:
    access_token: str = field(repr=False)
    expires_in: float
    session_id: str


def default_session_file(operator_id: str | None = None) -> Path:
    explicit = os.environ.get("AKY_SESSION_FILE", "").strip()
    if explicit:
        return Path(explicit)
    if operator_id:
        safe = re.sub(r"[^a-z0-9_-]", "_", operator_id.lower())
        return Path(tempfile.gettempdir()) / f"aky-operator-session-{safe}"
    return Path(tempfile.gettempdir()) / "aky-operator-session"


class ServiceSession:
    def __init__(
        self,
        fetch: Callable[[str | None], Grant],
        *,
        session_file: Path | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._fetch = fetch
        self._file = session_file
        self._clock = clock
        self._lock = threading.Lock()
        self._token: str | None = None
        self._renew_at = 0.0
        self._session_id = self._read()

    def token(self) -> str:
        with self._lock:
            if self._token is None or self._clock() >= self._renew_at:
                return self._renew()
            return self._token

    def renew(self, refused: str) -> None:
        """The bridge refused this token. If another thread has replaced it already, that is enough."""
        with self._lock:
            if self._token == refused:
                self._renew()

    def _renew(self) -> str:
        started = self._clock()  # before the request: a slow answer must not make the token look younger
        grant = self._fetch(self._session_id)
        self._token = grant.access_token
        self._renew_at = started + max(grant.expires_in - RENEW_BEFORE_SECONDS, grant.expires_in / 2)
        if grant.session_id != self._session_id:
            self._session_id = grant.session_id
            self._write()
        return grant.access_token

    def _read(self) -> str | None:
        try:
            text = self._file.read_text(encoding="ascii").strip() if self._file else ""
        except (OSError, ValueError):
            return None
        return text if SESSION_ID_RE.match(text) else None

    def _write(self) -> None:
        """Only the session id: without the service secret it opens nothing."""
        if self._file is None or self._session_id is None:
            return
        try:
            self._file.write_text(self._session_id, encoding="ascii")
        except OSError:
            pass  # the next command then starts its own session
