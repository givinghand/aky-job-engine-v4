"""Safe local directory resolution for AKY V4 operators.

Guarantees that local state, browser profiles, downloaded personal CV packages,
and encrypted DPAPI files stay strictly OUTSIDE:
- the Git repository,
- OneDrive / cloud-synced folders, and
- the user's personal Chrome / Edge browser profile directories.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
_SAFE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,48}$")


def _norm(path: Path) -> Path:
    return path.expanduser().resolve(strict=False)


def is_inside_repo(path: Path) -> bool:
    """Return True if ``path`` is inside or equal to the repository root."""
    target = _norm(path)
    repo = _norm(REPOSITORY_ROOT)
    return target == repo or target.is_relative_to(repo)


def is_inside_onedrive(path: Path) -> bool:
    """Return True if ``path`` resides under a Windows OneDrive sync root."""
    target = _norm(path)
    for var in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        raw = os.environ.get(var, "").strip()
        if raw:
            root = _norm(Path(raw))
            if target == root or target.is_relative_to(root):
                return True
    return any("onedrive" in part.lower() for part in target.parts)


def is_personal_browser_profile(path: Path) -> bool:
    """Return True if ``path`` points into the user's personal Chrome/Edge User Data directory."""
    target = _norm(path)
    low = target.as_posix().lower()
    personal_markers = (
        "/google/chrome/user data",
        "/microsoft/edge/user data",
        "/chromium/user data",
        "/brave-browser/user data",
    )
    return any(marker in low for marker in personal_markers)


def ensure_safe_local_dir(path: Path, *, purpose: str = "local state") -> Path:
    """Validate that ``path`` is outside repo, OneDrive, and personal browser profiles, then create it."""
    resolved = _norm(path)
    if is_inside_repo(resolved):
        raise ValueError(f"Refusing to place {purpose} inside the repository")
    if is_inside_onedrive(resolved):
        raise ValueError(f"Refusing to place {purpose} inside a OneDrive sync folder")
    if is_personal_browser_profile(resolved):
        raise ValueError(f"Refusing to use the user's personal browser profile for {purpose}")
    resolved.mkdir(parents=True, exist_ok=True)
    if not sys.platform.startswith("win"):
        os.chmod(resolved, 0o700)
    return resolved


def local_state_root() -> Path:
    """Return the user-private local state root outside the repo and OneDrive."""
    override = os.environ.get("AKY_LOCAL_STATE_DIR", "").strip()
    if override:
        return ensure_safe_local_dir(Path(override), purpose="AKY local state")
    if sys.platform.startswith("win"):
        base = os.environ.get("LOCALAPPDATA", "").strip()
        root = Path(base) / "AKY-V4" if base else Path.home() / "AppData" / "Local" / "AKY-V4"
    else:
        xdg = os.environ.get("XDG_DATA_HOME", "").strip()
        root = Path(xdg) / "aky-v4" if xdg else Path.home() / ".local" / "share" / "aky-v4"
    return ensure_safe_local_dir(root, purpose="AKY local state")


def default_desktop_lock_dir() -> Path:
    return ensure_safe_local_dir(local_state_root() / "locks", purpose="operator locks")


def default_desktop_packages_dir() -> Path:
    return ensure_safe_local_dir(local_state_root() / "packages", purpose="CV packages")


def default_desktop_postings_dir() -> Path:
    return ensure_safe_local_dir(local_state_root() / "postings", purpose="posting intake files")


def default_desktop_secrets_dir() -> Path:
    return ensure_safe_local_dir(local_state_root() / "secrets", purpose="DPAPI encrypted secrets")


def default_desktop_browser_profile_dir(profile_name: str = "default") -> Path:
    clean = profile_name.strip().lower()
    if not _SAFE_NAME_RE.match(clean):
        raise ValueError("Browser profile name must match ^[a-z0-9][a-z0-9_-]{0,48}$")
    return ensure_safe_local_dir(
        local_state_root() / "browser-profiles" / clean,
        purpose="isolated desktop browser profile",
    )


def default_desktop_session_file(operator_id: str) -> Path:
    safe_id = re.sub(r"[^a-z0-9_-]", "_", operator_id.lower()) or "local-op"
    sessions_dir = ensure_safe_local_dir(local_state_root() / "sessions", purpose="operator session id")
    return sessions_dir / f"{safe_id}.session"
