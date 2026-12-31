from __future__ import annotations

from pathlib import Path
from typing import Protocol

import httpx

from ..settings import Settings

BUCKET = "aky-private"


class StorageError(RuntimeError):
    pass


class Storage(Protocol):
    def put(self, key: str, raw: bytes, mime: str) -> None: ...
    def get(self, key: str) -> bytes: ...
    def delete(self, key: str) -> None: ...


class LocalStorage:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()

    def _path(self, key: str) -> Path:
        path = (self.root / key).resolve()
        if not path.is_relative_to(self.root):
            raise StorageError("BAD_KEY")
        return path

    def put(self, key: str, raw: bytes, mime: str) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)

    def get(self, key: str) -> bytes:
        return self._path(key).read_bytes()

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)


class SupabaseStorage:
    def __init__(self, s: Settings, client: httpx.Client | None = None) -> None:
        self.base = s.supabase_url.rstrip("/") + "/storage/v1"
        self.client = client or httpx.Client(timeout=60)
        self.headers = {"apikey": s.storage_credential}
        if s.storage_credential.startswith("eyJ"):  # legacy service_role JWT; new sb_secret keys go in apikey only
            self.headers["Authorization"] = f"Bearer {s.storage_credential}"

    def _call(self, method: str, path: str, **kw) -> httpx.Response:  # type: ignore[no-untyped-def]
        r = self.client.request(method, self.base + path, headers=self.headers | kw.pop("headers", {}), **kw)
        if r.status_code >= 400:
            raise StorageError(f"STORAGE_HTTP_{r.status_code}")
        return r

    def ensure_private_bucket(self) -> None:
        try:
            info = self._call("GET", f"/bucket/{BUCKET}").json()
        except StorageError:
            self._call(
                "POST", "/bucket", json={"id": BUCKET, "name": BUCKET, "public": False, "file_size_limit": 10_000_000}
            )
            return
        if info.get("public"):
            raise StorageError("BUCKET_IS_PUBLIC")

    def put(self, key: str, raw: bytes, mime: str) -> None:
        self._call("POST", f"/object/{BUCKET}/{key}", content=raw, headers={"Content-Type": mime, "x-upsert": "true"})

    def get(self, key: str) -> bytes:
        return self._call("GET", f"/object/authenticated/{BUCKET}/{key}").content

    def delete(self, key: str) -> None:
        self._call("DELETE", f"/object/{BUCKET}/{key}")

    def signed_url(self, key: str, seconds: int = 900) -> str:
        path = self._call("POST", f"/object/sign/{BUCKET}/{key}", json={"expiresIn": min(seconds, 3600)}).json()[
            "signedURL"
        ]
        return self.base + path


def storage(s: Settings) -> Storage:
    if s.supabase_url and s.storage_credential:
        return SupabaseStorage(s)
    if not s.dry_run:
        raise StorageError("STORAGE_NOT_CONFIGURED")
    return LocalStorage(s.var_dir / "storage")
