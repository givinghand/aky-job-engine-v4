"""Runtime configuration. Every live switch defaults to the safe side."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import quote

import yaml

ROOT = Path(os.environ.get("AKY_ROOT", Path(__file__).resolve().parents[2]))


def _flag(name: str, default: bool) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if raw in ("true", "1", "yes"):
        return True
    if raw in ("false", "0", "no"):
        return False
    return default  # empty or misspelled values fall back to the safe default


def _secret(name: str) -> str:
    return os.environ.get(name, "").strip()


def _database_url() -> str:
    """Forgives the two usual mistakes when a password is typed into Supabase's template: the template's brackets
    left around it, and special characters (@ / # ? :) that a URL needs in encoded form."""
    raw = _secret("DATABASE_URL").strip("\"'")
    m = re.fullmatch(r"(postgres(?:ql)?://[^:/@\s]+):(.*)@([^@\s]+)", raw)
    if not m or "YOUR" in m[2]:
        return raw
    password = re.sub(r"^\[(.+)\]$", r"\1", m[2])
    if not re.fullmatch(r"(?:[\w.~!$&'()*+,;=-]|%[0-9A-Fa-f]{2})*", password, re.A):
        password = quote(password, safe="")
    return f"{m[1]}:{password}@{m[3]}"


def _hosted_url() -> str:
    """Address of the hosted project's file storage. Its reference already stands in the database user name."""
    approved = config("hosted_database")
    if approved["approved"] is not True or approved.get("storage_approved") is not True:
        return ""
    m = re.match(r"postgres(?:ql)?://postgres\.([a-z0-9]{15,30}):", _database_url())
    return _secret("SUPABASE_URL") or (f"https://{m[1]}.supabase.co" if m else "")


@dataclass(frozen=True)
class Settings:
    database_url: str = field(default_factory=lambda: _database_url(), repr=False)
    dry_run: bool = field(default_factory=lambda: _flag("DRY_RUN", True))
    submission_enabled: bool = field(default_factory=lambda: _flag("APPLICATION_SUBMISSION_ENABLED", False))
    outreach_enabled: bool = field(default_factory=lambda: _flag("OUTREACH_SENDING_ENABLED", False))
    auto_scope: bool = field(default_factory=lambda: _flag("AUTO_APPROVED_SCOPE", False))
    # Its own approval: going LIVE alone deletes no file.
    cv_delete: bool = field(default_factory=lambda: _flag("CV_CLEANUP_DELETE", False))
    # Owner CV archive emails can be disabled so routine copies stay in Supabase Storage and Dashboard only.
    cv_archive_email: bool = field(default_factory=lambda: _flag("CV_ARCHIVE_EMAIL_ENABLED", True))
    kill_switch: bool = field(default_factory=lambda: _flag("SEND_KILL_SWITCH", False))
    candidate_email: str = field(default_factory=lambda: _secret("CANDIDATE_EMAIL"), repr=False)
    candidate_phone: str = field(default_factory=lambda: _secret("CANDIDATE_PHONE"), repr=False)
    data_key: str = field(default_factory=lambda: _secret("DATA_ENCRYPTION_KEY"), repr=False)
    # Files stay local until the owner approves the hosted project, see config/hosted_database.yaml.
    supabase_url: str = field(default_factory=lambda: _hosted_url())
    storage_credential: str = field(default_factory=lambda: _secret("SUPABASE_STORAGE_CREDENTIAL"), repr=False)
    todoist_token: str = field(default_factory=lambda: _secret("TODOIST_API_TOKEN"), repr=False)
    hunter_key: str = field(default_factory=lambda: _secret("HUNTER_API_KEY"), repr=False)
    var_dir: Path = field(default_factory=lambda: Path(os.environ.get("AKY_VAR_DIR", ROOT / "var")))


# The two settings files that describe a person and not the engine. They are part of the profile.
PERSONAL = {"search_profiles", "ats_terms"}


def profile_dir() -> Path:
    """The candidate profile in use. pipelines/profile.py points AKY_PROFILE_DIR at the owner's private one."""
    return Path(os.environ.get("AKY_PROFILE_DIR") or ROOT / "examples" / "profile")


@lru_cache
def _yaml(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


@lru_cache
def _json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def config(name: str) -> dict[str, Any]:
    return _yaml((profile_dir() if name in PERSONAL else ROOT / "config") / f"{name}.yaml")


def data(name: str) -> Any:
    """Facts, texts and lists of the candidate."""
    return _json(profile_dir() / f"{name}.json")


def limit(name: str, ceiling: str | None = None) -> int:
    """Configured limit; the environment may lower it but not lift it over the policy ceiling."""
    value = int(os.environ.get(f"MAX_{name.upper()}", "") or config("send_limits")[name])
    return min(value, int(config("policy")["ceilings"][ceiling])) if ceiling else value
