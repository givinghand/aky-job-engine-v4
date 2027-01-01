"""Fails when a credential, a personal contact detail or a private file is in the tree or anywhere in Git history. Prints places, never values."""

from __future__ import annotations

import re
import subprocess
import sys

PATTERNS = {
    "private key": r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    "github token": r"\b(gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})",
    "google": r"\b(AIza[\w-]{35}|GOCSPX-[\w-]{20,}|1//0[\w-]{30,})",
    "llm key": r"\bsk-(ant-)?[A-Za-z0-9_-]{30,}",
    "jwt": r"\beyJ[\w-]{15,}\.eyJ[\w-]{15,}\.[\w-]{10,}",
    "supabase": r"\b(sb_secret_[\w-]{20,}|sbp_[0-9a-f]{40})",
    "bridge token": r"\baky_(?!0{64})[0-9a-f]{64}\b",
    "app password": r"(?i)password\W{1,6}[a-z]{4} [a-z]{4} [a-z]{4} [a-z]{4}\b",
    "database password": r"postgres(ql)?://[^:/\s@]+:(?!postgres@|\[|<|PASSWORD|\$)[^@\s]{6,}@",
    "turkish mobile": r"\+90(?![ .-]?555[ .-]?000[ .-]?0000\b)[ .-]?5\d{2}[ .-]?\d{3}[ .-]?\d{2}[ .-]?\d{2}\b",
    "private mailbox": r"\b[\w.+-]+@(gmail|hotmail|outlook|icloud|yahoo)\.com\b",
}

# Generated CVs, database copies, key files. The cover of the invented example candidate is the one document in the tree.
PRIVATE_FILE = re.compile(
    r"(?i)(\.(pdf|docx?|enc|dump|bak|sqlite3?|db|pem|key|p12|zip|eml|token)|(^|/)\.env(\.(?!example$)[^/]*)?)$"
)
ALLOWED = {"examples/profile/cover.pdf"}


def private_files(paths: set[str]) -> list[str]:
    return [f"{p}: private file" for p in paths if p not in ALLOWED and PRIVATE_FILE.search(p)]


def scan(name: str, text: str) -> list[str]:
    return [f"{name}: {kind}" for kind, p in PATTERNS.items() if re.search(p, text)]


def git(*args: str) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True, encoding="utf-8", errors="replace").stdout


def main() -> int:
    hits = []
    for path in git("ls-files").splitlines():
        if not path.endswith(".ttf"):
            hits += scan(path, git("show", f":{path}"))
    for commit in git("rev-list", "--all").split():
        hits += scan(f"commit {commit[:12]}", git("show", "--format=%B", "--unified=0", commit, "--", ".", ":!*.ttf"))
    ever = set(git("log", "--all", "--name-only", "--format=").splitlines()) | set(git("ls-files").splitlines())
    hits += private_files(ever)
    print("\n".join(sorted(set(hits))) or "clean")
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
