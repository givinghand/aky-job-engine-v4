from __future__ import annotations

import base64
import hashlib
from functools import lru_cache

from cryptography.fernet import Fernet, InvalidToken

from ..settings import Settings

# Protects nothing real: DRY_RUN rows only hold synthetic addresses. Live mode refuses to start without a key.
_DRY_RUN_KEY = b"ZHJ5LXJ1bi1vbmx5LW5vdC1hLXNlY3JldC1rZXktMDA="


class CryptoError(RuntimeError):
    pass


def fernet(secret: str, name: str) -> Fernet:
    """A generated Fernet key, or any long random password typed into GitHub Secrets."""
    try:
        return Fernet(secret.encode())
    except ValueError:
        pass
    if len(secret) < 24:
        raise CryptoError(f"{name}_TOO_SHORT")
    raw = hashlib.scrypt(secret.encode(), salt=name.encode(), n=2**14, r=8, p=1, dklen=32)
    return Fernet(base64.urlsafe_b64encode(raw))


@lru_cache(maxsize=4)
def _derived(secret: str) -> Fernet:
    return fernet(secret, "DATA_ENCRYPTION_KEY")


def _fernet(s: Settings) -> Fernet:
    if s.data_key:
        return _derived(s.data_key)
    if not s.dry_run:
        raise CryptoError("DATA_ENCRYPTION_KEY_MISSING")
    return Fernet(_DRY_RUN_KEY)


def encrypt(text: str, s: Settings) -> str:
    return _fernet(s).encrypt(text.encode()).decode()


def decrypt(token: str, s: Settings) -> str:
    try:
        return _fernet(s).decrypt(token.encode()).decode()
    except InvalidToken:
        raise CryptoError("DECRYPT_FAILED") from None


def email_hash(address: str) -> str:
    return hashlib.sha256(address.strip().lower().encode()).hexdigest()
