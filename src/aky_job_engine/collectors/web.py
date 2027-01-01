"""Reading a company's own careers site: HTTPS, a public host name, robots.txt obeyed, one request at a time."""

from __future__ import annotations

import ipaddress
import time
from types import TracebackType
from urllib.parse import urlsplit

import httpx

from operators.core.auth import is_restricted_url

from ..net import MAX_BYTES, SourceError
from ..pipelines.career_source import AGENT, Reader, Refused

PAUSE = 0.5  # seconds between two requests to one site


def public(url: str) -> bool:
    """An address that may be asked: a name on the public web, on a platform that does not forbid programs."""
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        if parts.scheme != "https" or parts.port not in (None, 443) or parts.username or "." not in host:
            return False
    except ValueError:
        return False
    try:
        ipaddress.ip_address(host)
        return False
    except ValueError:
        pass
    return not host.endswith((".local", ".internal", ".localhost")) and not is_restricted_url(url)


class Web:
    def __init__(self, client: httpx.Client | None = None, pause: float = PAUSE) -> None:
        self.own = client is None
        self.client = client or httpx.Client(timeout=20, follow_redirects=True, headers={"User-Agent": AGENT})
        self.reader, self.pause, self.asked = Reader(self.client), 0.0 if client else pause, 0

    def __enter__(self) -> Web:
        return self

    def __exit__(self, a: type[BaseException] | None, b: BaseException | None, c: TracebackType | None) -> None:
        if self.own:
            self.client.close()

    def get(self, url: str) -> httpx.Response:
        if not public(url):
            raise SourceError("HOST_NOT_ALLOWED")
        if self.asked:
            time.sleep(self.pause)
        self.asked += 1
        try:
            r = self.reader.get(url)
        except Refused as exc:
            raise SourceError(str(exc)) from None
        except httpx.HTTPStatusError as exc:
            raise SourceError(f"HTTP_{exc.response.status_code}") from None
        except (httpx.HTTPError, httpx.InvalidURL, UnicodeError):
            raise SourceError("NETWORK_ERROR") from None
        if not public(str(r.url)):
            raise SourceError("HOST_NOT_ALLOWED")
        if len(r.content) > MAX_BYTES:
            raise SourceError("RESPONSE_TOO_LARGE")
        return r
