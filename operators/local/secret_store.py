"""OS-backed secret storage for the AKY V4 Desktop operator (antigravity-desktop-v4).

Security guarantees:
- Primary backend on Windows: Windows Credential Manager (advapi32.dll CredWriteW / CredReadW / CredDeleteW).
- Fallback backend on Windows: Windows DPAPI (crypt32.dll CryptProtectData / CryptUnprotectData)
  storing only user-bound encrypted blobs under ``%LOCALAPPDATA%\\AKY-V4\\secrets`` (outside repo & OneDrive).
- Never writes plaintext secrets to disk, repository, OneDrive, logs, stdout, or chat history.
- Validates Bridge service-secret contract format before storing or returning.
"""

from __future__ import annotations

import ctypes
import re
import sys
from ctypes import wintypes
from pathlib import Path
from typing import Any, Protocol

from operators.core.config import BRIDGE_TOKEN_RE, OPERATOR_ID_RE
from operators.local.paths import default_desktop_secrets_dir, ensure_safe_local_dir

CRED_TYPE_GENERIC = 1
CRED_PERSIST_LOCAL_MACHINE = 2
CRYPTPROTECT_UI_FORBIDDEN = 0x01
TARGET_PREFIX = "AKY-V4:service-secret:"


class SecretStoreError(RuntimeError):
    """Safe error raised by desktop secret storage (never contains secret material)."""


class DesktopSecretStore(Protocol):
    backend_name: str

    def store(self, operator_id: str, secret: str) -> None: ...

    def load(self, operator_id: str) -> str | None: ...

    def delete(self, operator_id: str) -> bool: ...

    def status(self, operator_id: str) -> dict[str, Any]: ...


def _validate_operator_id(operator_id: str) -> str:
    clean = operator_id.strip()
    if not OPERATOR_ID_RE.match(clean):
        raise ValueError("operator_id must match ^[a-z0-9_-]{2,40}$")
    return clean


def _validate_secret(secret: str) -> str:
    clean = secret.strip()
    if not BRIDGE_TOKEN_RE.match(clean):
        raise ValueError("Service secret must match contract format (aky_ + 64 lowercase hex chars)")
    return clean


def _target_name(operator_id: str) -> str:
    return f"{TARGET_PREFIX}{_validate_operator_id(operator_id)}"


class InMemorySecretStore:
    """In-memory test double implementing DesktopSecretStore (cross-platform)."""

    backend_name = "in-memory-test"

    def __init__(self) -> None:
        self._items: dict[str, str] = {}

    def store(self, operator_id: str, secret: str) -> None:
        self._items[_validate_operator_id(operator_id)] = _validate_secret(secret)

    def load(self, operator_id: str) -> str | None:
        val = self._items.get(_validate_operator_id(operator_id))
        return _validate_secret(val) if val else None

    def delete(self, operator_id: str) -> bool:
        return self._items.pop(_validate_operator_id(operator_id), None) is not None

    def status(self, operator_id: str) -> dict[str, Any]:
        op = _validate_operator_id(operator_id)
        return {"backend": self.backend_name, "operator_id": op, "configured": op in self._items}


class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]


class _CREDENTIALW(ctypes.Structure):
    _fields_ = [
        ("Flags", wintypes.DWORD),
        ("Type", wintypes.DWORD),
        ("TargetName", wintypes.LPWSTR),
        ("Comment", wintypes.LPWSTR),
        ("LastWritten", _FILETIME),
        ("CredentialBlobSize", wintypes.DWORD),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
        ("Persist", wintypes.DWORD),
        ("AttributeCount", wintypes.DWORD),
        ("Attributes", ctypes.c_void_p),
        ("TargetAlias", wintypes.LPWSTR),
        ("UserName", wintypes.LPWSTR),
    ]


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


# The DLLs exist on Windows only; every use below is behind a ``sys.platform`` check.
_advapi32: Any = None
_crypt32: Any = None
_kernel32: Any = None

if sys.platform == "win32":
    _advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    _advapi32.CredWriteW.argtypes = [ctypes.POINTER(_CREDENTIALW), wintypes.DWORD]
    _advapi32.CredWriteW.restype = wintypes.BOOL
    _advapi32.CredReadW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.POINTER(_CREDENTIALW)),
    ]
    _advapi32.CredReadW.restype = wintypes.BOOL
    _advapi32.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
    _advapi32.CredDeleteW.restype = wintypes.BOOL
    _advapi32.CredFree.argtypes = [ctypes.c_void_p]
    _advapi32.CredFree.restype = None

    _crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    _crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        wintypes.LPCWSTR,
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DATA_BLOB),
    ]
    _crypt32.CryptProtectData.restype = wintypes.BOOL
    _crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        ctypes.POINTER(wintypes.LPWSTR),
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DATA_BLOB),
    ]
    _crypt32.CryptUnprotectData.restype = wintypes.BOOL

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    _kernel32.LocalFree.restype = ctypes.c_void_p


class WindowsCredentialManagerStore:
    """Stores operator service secrets in Windows Credential Manager (user Vault)."""

    backend_name = "windows-credential-manager"

    def __init__(self, *, target_prefix: str = TARGET_PREFIX) -> None:
        self._prefix = target_prefix

    def _target(self, operator_id: str) -> str:
        return f"{self._prefix}{_validate_operator_id(operator_id)}"

    def store(self, operator_id: str, secret: str) -> None:
        if sys.platform != "win32":
            raise SecretStoreError("WINDOWS_CREDENTIAL_MANAGER_UNAVAILABLE")
        op = _validate_operator_id(operator_id)
        clean_secret = _validate_secret(secret)
        raw = clean_secret.encode("utf-8")
        buf = (ctypes.c_ubyte * len(raw)).from_buffer_copy(raw)
        cred = _CREDENTIALW()
        cred.Flags = 0
        cred.Type = CRED_TYPE_GENERIC
        cred.TargetName = self._target(op)
        cred.Comment = "AKY V4 Desktop operator service secret (DRY_RUN)"
        cred.CredentialBlobSize = len(raw)
        cred.CredentialBlob = buf
        cred.Persist = CRED_PERSIST_LOCAL_MACHINE
        cred.UserName = op
        if not _advapi32.CredWriteW(ctypes.byref(cred), 0):
            code = ctypes.get_last_error()
            raise SecretStoreError(f"CRED_WRITE_FAILED:{code}")

    def load(self, operator_id: str) -> str | None:
        if sys.platform != "win32":
            return None
        op = _validate_operator_id(operator_id)
        pcred = ctypes.POINTER(_CREDENTIALW)()
        if not _advapi32.CredReadW(self._target(op), CRED_TYPE_GENERIC, 0, ctypes.byref(pcred)):
            code = ctypes.get_last_error()
            if code == 1168:  # ERROR_NOT_FOUND
                return None
            raise SecretStoreError(f"CRED_READ_FAILED:{code}")
        try:
            size = int(pcred.contents.CredentialBlobSize)
            if size <= 0 or not pcred.contents.CredentialBlob:
                return None
            raw = bytes(pcred.contents.CredentialBlob[:size])
            return _validate_secret(raw.decode("utf-8"))
        finally:
            _advapi32.CredFree(pcred)

    def delete(self, operator_id: str) -> bool:
        if sys.platform != "win32":
            return False
        op = _validate_operator_id(operator_id)
        if not _advapi32.CredDeleteW(self._target(op), CRED_TYPE_GENERIC, 0):
            code = ctypes.get_last_error()
            if code == 1168:  # ERROR_NOT_FOUND
                return False
            raise SecretStoreError(f"CRED_DELETE_FAILED:{code}")
        return True

    def status(self, operator_id: str) -> dict[str, Any]:
        op = _validate_operator_id(operator_id)
        configured = False
        if sys.platform == "win32":
            configured = self.load(op) is not None
        return {"backend": self.backend_name, "operator_id": op, "configured": configured}


def dpapi_protect(plaintext: bytes, *, entropy: bytes = b"AKY-V4-DESKTOP") -> bytes:
    """Encrypt bytes using Windows DPAPI bound to the current Windows user."""
    if sys.platform != "win32":
        raise SecretStoreError("WINDOWS_DPAPI_UNAVAILABLE")
    in_buf = ctypes.create_string_buffer(plaintext, len(plaintext))
    in_blob = _DATA_BLOB(len(plaintext), in_buf)
    ent_buf = ctypes.create_string_buffer(entropy, len(entropy))
    ent_blob = _DATA_BLOB(len(entropy), ent_buf)
    out_blob = _DATA_BLOB()
    if not _crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        "AKY-V4",
        ctypes.byref(ent_blob),
        None,
        None,
        CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    ):
        raise SecretStoreError(f"DPAPI_PROTECT_FAILED:{ctypes.get_last_error()}")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        _kernel32.LocalFree(out_blob.pbData)


def dpapi_unprotect(ciphertext: bytes, *, entropy: bytes = b"AKY-V4-DESKTOP") -> bytes:
    """Decrypt bytes previously protected by ``dpapi_protect`` for the current Windows user."""
    if sys.platform != "win32":
        raise SecretStoreError("WINDOWS_DPAPI_UNAVAILABLE")
    in_buf = ctypes.create_string_buffer(ciphertext, len(ciphertext))
    in_blob = _DATA_BLOB(len(ciphertext), in_buf)
    ent_buf = ctypes.create_string_buffer(entropy, len(entropy))
    ent_blob = _DATA_BLOB(len(entropy), ent_buf)
    out_blob = _DATA_BLOB()
    if not _crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        ctypes.byref(ent_blob),
        None,
        None,
        CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    ):
        raise SecretStoreError(f"DPAPI_UNPROTECT_FAILED:{ctypes.get_last_error()}")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        _kernel32.LocalFree(out_blob.pbData)


class WindowsDpapiFileStore:
    """Stores DPAPI-encrypted secret blobs outside the repo and OneDrive."""

    backend_name = "windows-dpapi"

    def __init__(self, directory: Path | None = None) -> None:
        self._dir = directory

    def _path(self, operator_id: str) -> Path:
        op = _validate_operator_id(operator_id)
        safe = re.sub(r"[^a-z0-9_-]", "_", op)
        root = ensure_safe_local_dir(self._dir, purpose="DPAPI secrets") if self._dir else default_desktop_secrets_dir()
        return root / f"{safe}.dpapi"

    def store(self, operator_id: str, secret: str) -> None:
        op = _validate_operator_id(operator_id)
        clean_secret = _validate_secret(secret)
        blob = dpapi_protect(clean_secret.encode("utf-8"), entropy=f"AKY-V4:{op}".encode())
        path = self._path(op)
        path.write_bytes(blob)

    def load(self, operator_id: str) -> str | None:
        if sys.platform != "win32":
            return None
        op = _validate_operator_id(operator_id)
        path = self._path(op)
        if not path.is_file():
            return None
        raw = dpapi_unprotect(path.read_bytes(), entropy=f"AKY-V4:{op}".encode())
        return _validate_secret(raw.decode("utf-8"))

    def delete(self, operator_id: str) -> bool:
        op = _validate_operator_id(operator_id)
        path = self._path(op)
        if not path.is_file():
            return False
        path.unlink(missing_ok=True)
        return True

    def status(self, operator_id: str) -> dict[str, Any]:
        op = _validate_operator_id(operator_id)
        configured = False
        if sys.platform == "win32":
            configured = self._path(op).is_file()
        return {"backend": self.backend_name, "operator_id": op, "configured": configured}


class CompositeDesktopSecretStore:
    """Tries Windows Credential Manager first, falling back cleanly to Windows DPAPI."""

    backend_name = "windows-credential-manager+dpapi"

    def __init__(
        self,
        primary: DesktopSecretStore | None = None,
        fallback: DesktopSecretStore | None = None,
    ) -> None:
        self.primary: DesktopSecretStore = primary or WindowsCredentialManagerStore()
        self.fallback: DesktopSecretStore = fallback or WindowsDpapiFileStore()

    def store(self, operator_id: str, secret: str) -> None:
        try:
            self.primary.store(operator_id, secret)
            return
        except SecretStoreError:
            self.fallback.store(operator_id, secret)

    def load(self, operator_id: str) -> str | None:
        for store in (self.primary, self.fallback):
            try:
                value = store.load(operator_id)
            except SecretStoreError:
                continue
            if value:
                return value
        return None

    def delete(self, operator_id: str) -> bool:
        removed = False
        for store in (self.primary, self.fallback):
            try:
                removed = store.delete(operator_id) or removed
            except SecretStoreError:
                continue
        return removed

    def status(self, operator_id: str) -> dict[str, Any]:
        op = _validate_operator_id(operator_id)
        primary_ok = False
        fallback_ok = False
        try:
            primary_ok = bool(self.primary.status(op).get("configured"))
        except SecretStoreError:
            pass
        try:
            fallback_ok = bool(self.fallback.status(op).get("configured"))
        except SecretStoreError:
            pass
        active = self.primary.backend_name if primary_ok else (self.fallback.backend_name if fallback_ok else "none")
        return {
            "backend": active,
            "operator_id": op,
            "configured": primary_ok or fallback_ok,
        }


def default_desktop_secret_store() -> CompositeDesktopSecretStore:
    return CompositeDesktopSecretStore()


def load_desktop_secret(operator_id: str, store: DesktopSecretStore | None = None) -> str | None:
    """Safely look up the desktop service secret for ``operator_id`` (returns None if not configured)."""
    if sys.platform != "win32" and store is None:
        return None
    active = store or default_desktop_secret_store()
    try:
        return active.load(operator_id)
    except (SecretStoreError, ValueError):
        return None
