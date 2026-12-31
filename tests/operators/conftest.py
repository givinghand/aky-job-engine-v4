"""Shared fixtures for AKY V4 operator tests (allows loopback 127.0.0.1 only when requested)."""

from __future__ import annotations

import httpx
import pytest

_ORIG_HANDLE_REQUEST = httpx.HTTPTransport.handle_request


@pytest.fixture
def allow_loopback_httpx(monkeypatch):
    """Allow httpx requests strictly to 127.0.0.1/localhost; refuse every external host."""

    def guarded(self, request):
        if request.url.host not in {"127.0.0.1", "localhost"}:
            raise AssertionError(f"EXTERNAL_NETWORK_CALL_IN_TEST:{request.url.host}")
        return _ORIG_HANDLE_REQUEST(self, request)

    monkeypatch.setattr("httpx.HTTPTransport.handle_request", guarded)
