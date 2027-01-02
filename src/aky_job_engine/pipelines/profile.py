"""The candidate's private profile: kept in the private bucket, never in this repository.

`profile/manifest.json` names every file with its SHA-256; the files stand under `profile/<version>/`. A run on the hosted
database fetches them into a temporary folder and stops if one is missing or changed. It never falls back to the example."""

from __future__ import annotations

import atexit
import hashlib
import json
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any

import yaml

from ..adapters.storage import Storage, StorageError, SupabaseStorage, storage
from ..settings import ROOT, Settings

REQUIRED = (
    "career_profile.json",
    "achievements.json",
    "approved_answer_bank.json",
    "company_registry.json",
    "registry_verification.json",
    "writing.json",
    "search_profiles.yaml",
    "ats_terms.yaml",
    "cover.pdf",
)
MANIFEST = "profile/manifest.json"
NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*(/[A-Za-z0-9_][A-Za-z0-9_.-]*)?")


class ProfileError(RuntimeError):
    pass


def sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def hosted(s: Settings) -> bool:
    """A Supabase address. There the example profile must never be used."""
    return (
        bool(re.match(r"postgres(ql)?://postgres\.[a-z0-9]{15,30}:", s.database_url))
        or "supabase.co" in (s.database_url.rsplit("@", 1)[-1])
    )


def lock() -> dict[str, Any]:
    return yaml.safe_load((ROOT / "config" / "profile_lock.yaml").read_text(encoding="utf-8"))


def upload(store: Storage, folder: Path) -> dict[str, Any]:
    """Files first, the manifest last: a run sees either the old profile or the complete new one."""
    files = {p.relative_to(folder).as_posix(): p.read_bytes() for p in sorted(folder.rglob("*")) if p.is_file()}
    missing = [n for n in REQUIRED if n not in files]
    if missing or not all(NAME.fullmatch(n) for n in files):
        raise ProfileError("PROFILE_INCOMPLETE")
    listed = {n: sha(raw) for n, raw in files.items()}
    version = sha(json.dumps(listed, sort_keys=True).encode())[:16]
    for name, raw in files.items():
        store.put(f"profile/{version}/{name}", raw, "application/octet-stream")
        if sha(store.get(f"profile/{version}/{name}")) != listed[name]:
            raise ProfileError("PROFILE_FILE_CHANGED")
    store.put(MANIFEST, json.dumps({"version": version, "files": listed}).encode(), "application/json")
    return {"version": version, "files": len(files)}


def fetch(store: Storage, folder: Path) -> dict[str, Any]:
    try:
        manifest = json.loads(store.get(MANIFEST))
    except (StorageError, OSError) as exc:
        raise ProfileError("PROFILE_MISSING") from exc
    listed: dict[str, str] = manifest["files"]
    if any(n not in listed for n in REQUIRED) or not all(NAME.fullmatch(n) for n in listed):
        raise ProfileError("PROFILE_INCOMPLETE")
    for name, digest in listed.items():
        if name.startswith("archive/"):  # masters and old notes; only `check` reads them
            continue
        try:
            raw = store.get(f"profile/{manifest['version']}/{name}")
        except (StorageError, OSError) as exc:
            raise ProfileError("PROFILE_MISSING") from exc
        if sha(raw) != digest:
            raise ProfileError("PROFILE_FILE_CHANGED")
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
    return manifest


def fetch_version(store: Storage, version: str, folder: Path) -> None:
    """An earlier profile. The bucket keeps every version, and a version is the fingerprint of the list of its files."""
    top = f"profile/{version}/"
    files = {k.removeprefix(top): store.get(k) for k in store.sizes(top)}
    listed = {n: sha(raw) for n, raw in sorted(files.items())}
    if not files or sha(json.dumps(listed, sort_keys=True).encode())[:16] != version:
        raise ProfileError("PROFILE_VERSION_DAMAGED")
    for name, raw in files.items():
        if NAME.fullmatch(name) and not name.startswith("archive/"):
            path = folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)


def verify_lock(folder: Path) -> None:
    """The master CV text and its cover are the ones the owner locked. Their hashes stand in config/profile_lock.yaml."""
    from .validate import master_hash

    want = lock()
    if sha((folder / "cover.pdf").read_bytes()) != want["cover_sha256"]:
        raise ProfileError("MASTER_COVER_CHANGED")
    if master_hash() != want["master_text_sha256"]:
        raise ProfileError("MASTER_TEXT_CHANGED")


def activate(s: Settings, store: Storage | None = None) -> dict[str, Any] | None:
    """Called once before any work. Without the hosted database the example profile (or AKY_PROFILE_DIR) stays in use."""
    if not hosted(s):
        return None
    if store is None:
        store = storage(s)
        if not isinstance(store, SupabaseStorage):
            raise ProfileError("PROFILE_STORAGE_NOT_CONFIGURED")
    folder = Path(tempfile.mkdtemp(prefix="profile-"))  # readable by this user only
    atexit.register(shutil.rmtree, folder, ignore_errors=True)
    manifest = fetch(store, folder)
    try:  # optional: the Turkish sentences for letters, delivered apart from the locked profile
        (folder / "letter_tr.json").write_bytes(store.get("letter/tr.json"))
    except (StorageError, OSError):
        pass
    os.environ["AKY_PROFILE_DIR"] = str(folder)
    os.environ["AKY_PROFILE_VERSION"] = str(manifest["version"])
    verify_lock(folder)
    return manifest


SAMPLES = (
    ("Project Controls Manager", "earned value, budget, cost reporting, change orders, dashboards"),
    ("Cost Engineer", "cost control, value engineering, budget, BIM, SAP, invoices"),
    ("Contracts Manager", "FIDIC contract administration, claims, disputes, subcontract agreements, negotiation"),
    ("Bid Manager", "tender, bids, proposals, RFP, procurement, vendors, cash flow, risk"),
    ("Planning Engineer", "Primavera P6, schedule, critical path, KPIs, baseline"),
)


def check(s: Settings, store: Storage) -> dict[str, Any]:
    """Proof without content: master PDFs against their lock, and one CV and letter per role family. Prints hashes only."""
    from ..adapters import documents as docs
    from . import compose, validate
    from .requirements import extract

    manifest = json.loads(store.get(MANIFEST))
    masters = {}
    for name, digest in lock()["masters"].items():
        raw = store.get(f"profile/{manifest['version']}/archive/{name}")
        masters[name] = sha(raw) == digest
    plain = Settings(candidate_email="person@example.com", candidate_phone="+90 000")
    built, failed = [], 0
    for (title, text), family in zip(SAMPLES, compose.FAMILY_TAGS, strict=True):
        req = extract(title, text)
        doc, letter = compose.cv(family, req, plain, title, text), compose.letter("Acme", title, family, req)
        report = validate.document(doc, letter, title, text, "Acme")
        pdf = docs.cv_pdf(doc)
        errors = report["errors"] + docs.check_pdf(pdf, validate.flat(doc), 3)
        failed += bool(errors)
        built.append(sha(pdf)[:16])
    out = {
        "files": len(manifest["files"]),
        "master_text": validate.master_hash() == lock()["master_text_sha256"],
        "master_files": masters,
        "cv_samples": built,
        "cv_failed": failed,
    }
    if failed or not out["master_text"] or not masters or not all(masters.values()):
        raise ProfileError("PROFILE_CHECK_FAILED")
    return out
