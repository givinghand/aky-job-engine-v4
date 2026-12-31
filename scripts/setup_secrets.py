"""Puts the secrets of MANUAL_ACTIONS.md into GitHub Actions without showing or storing them.

Needs the GitHub CLI signed in (`gh auth login`). Leave an answer empty to skip it.
Generated encryption keys are also written to private/keys.txt (ignored by Git): move them to a password manager."""

from __future__ import annotations

import getpass
import subprocess
import sys
from pathlib import Path

REPO = subprocess.run(
    ["gh", "repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner"], capture_output=True, text=True
).stdout.strip()  # the repository of the current folder
ASK = {
    "database": ["DATABASE_URL", "SUPABASE_STORAGE_CREDENTIAL"],
    "contact": ["CANDIDATE_EMAIL", "CANDIDATE_PHONE"],
    "gmail": ["GMAIL_APP_PASSWORD"],
    "todoist": ["TODOIST_API_TOKEN"],
    "optional": ["ADZUNA_APP_ID", "ADZUNA_APP_KEY", "HUNTER_API_KEY"],
}
PRIVATE = Path(__file__).resolve().parents[1] / "private"


def put(name: str, value: str) -> None:
    # The value goes through standard input, so it never shows in the process list or shell history.
    subprocess.run(["gh", "secret", "set", name, "--repo", REPO], input=value, text=True, check=True)


def existing() -> str:
    return subprocess.run(["gh", "secret", "list", "--repo", REPO], capture_output=True, text=True, check=True).stdout


def keys() -> None:
    from cryptography.fernet import Fernet

    have = existing()
    PRIVATE.mkdir(mode=0o700, exist_ok=True)
    for name in ("DATA_ENCRYPTION_KEY", "BACKUP_ENCRYPTION_KEY"):
        if name in have:  # replacing one makes existing contacts or backups unreadable
            print(f"{name}: already set, left as it is")
            continue
        value = Fernet.generate_key().decode()
        file = PRIVATE / "keys.txt"
        file.touch(mode=0o600)
        with file.open("a", encoding="utf-8") as f:
            f.write(f"{name}={value}\n")
        put(name, value)


def main() -> int:
    groups = sys.argv[1:] or ["keys", *ASK]
    if not set(groups) <= {"keys", *ASK}:
        print("Usage: setup_secrets.py [keys] [" + "] [".join(ASK) + "]")
        return 2
    for group in groups:
        if group == "keys":
            keys()
            continue
        for name in ASK[group]:
            value = getpass.getpass(f"{name} (hidden, empty = skip): ").strip()
            if value:
                put(name, value)
    print("Done. Now run Actions > Manual operation > doctor.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
