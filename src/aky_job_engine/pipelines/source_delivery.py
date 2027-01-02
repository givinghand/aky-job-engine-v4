"""Brings the source file into the private bucket from a place that only has the public run log and a dispatch input.

The file names the target companies, so it never travels readable: the run makes a key pair, keeps the private key in the
private bucket and prints the public one; the sender encrypts the file with it. The key is removed after one use.
"""

from __future__ import annotations

import base64
import gzip
import json
from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from ..adapters.storage import Storage
from ..database import Conn, audit
from . import source_import

KEY = "sources/delivery.key"
OAEP = padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None)


def new_key(store: Storage) -> str:
    private = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    pem = private.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    store.put(KEY, pem, "application/x-pem-file")
    public = private.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return base64.b64encode(public).decode()


def seal(public_key: str, raw: bytes) -> str:
    """The sender's side."""
    public = serialization.load_der_public_key(base64.b64decode(public_key))
    assert isinstance(public, rsa.RSAPublicKey)  # noqa: S101
    session = Fernet.generate_key()
    body = Fernet(session).encrypt(gzip.compress(raw, 9)).decode()
    return base64.b64encode(public.encrypt(session, OAEP)).decode() + "." + body


def _open(store: Storage, sealed: str) -> bytes:
    private = serialization.load_pem_private_key(store.get(KEY), password=None)
    assert isinstance(private, rsa.RSAPrivateKey)  # noqa: S101
    try:
        head, body = sealed.strip().split(".", 1)
        return gzip.decompress(Fernet(private.decrypt(base64.b64decode(head), OAEP)).decrypt(body.encode()))
    except (ValueError, InvalidToken, OSError):
        raise ValueError("SEALED_FILE_NOT_READABLE") from None


def receive(store: Storage, sealed: str) -> int:
    """Stores the file and returns the number of companies in it."""
    raw = _open(store, sealed)
    n = len(source_import.parse(raw))
    store.put(source_import.FILE, raw, "application/json")
    store.delete(KEY)
    return n


def receive_answers(conn: Conn, store: Storage, sealed: str) -> dict[str, Any]:
    """The candidate's own answers, sealed the same way, into the central answer bank. Returns names, never a value."""
    try:
        rows = [
            (str(r["key"]), str(r["value"]), str(r.get("scope") or "default")) for r in json.loads(_open(store, sealed))
        ]
    except (json.JSONDecodeError, KeyError, TypeError, AttributeError):
        raise ValueError("ANSWERS_NOT_READABLE") from None
    for key, value, scope in rows:
        conn.execute("select save_scoped_answer(%s, %s, %s)", (key, value, scope))
    audit(conn, "answer_bank", "upload", "ANSWERS_SAVED", {"keys": sorted({k for k, _, _ in rows})}, "owner")
    conn.commit()
    store.delete(KEY)
    return {"saved": sorted(f"{key}@{scope}" for key, _, scope in rows)}


LETTER_TR = "letter/tr.json"


def receive_letter_tr(store: Storage, sealed: str) -> dict[str, int]:
    """The Turkish sentences of the candidate's facts, sealed the same way. Returns counts, never a sentence."""
    from . import compose, letters

    try:
        given = json.loads(_open(store, sealed))["facts"]
        clean = {str(k): str(v).strip() for k, v in given.items() if 0 < len(str(v).strip()) <= 600}
    except (json.JSONDecodeError, KeyError, TypeError, AttributeError):
        raise ValueError("SENTENCES_NOT_READABLE") from None
    bank = {letters.key_of(f["text"]) for f in compose.facts().values() if f["type"] in ("bullet", "impact")}
    store.put(LETTER_TR, json.dumps({"facts": clean}, ensure_ascii=False).encode(), "application/json")
    store.delete(KEY)
    return {"sentences": len(clean), "matched": len(bank & set(clean)), "facts": len(bank)}
