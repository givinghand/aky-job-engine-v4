"""Puts the dashboard together for GitHub Pages: dashboard/ plus the two public values of the hosted project.

    SUPABASE_PUBLISHABLE_KEY=... python scripts/build_dashboard.py OUT

It stops when the key is anything but a public one, because everything it writes can be read by anyone. Prints codes, never values."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import sys
from pathlib import Path

from aky_job_engine.settings import Settings

SOURCE = Path(__file__).resolve().parents[1] / "dashboard"
SECRET = re.compile(
    rb"sb_secret_|service_role|postgres(ql)?://|gh[pousr]_[A-Za-z0-9]{20}|github_pat_|\baky_[0-9a-f]{64}"
)


def public_key(value: str) -> bool:
    """A publishable key, or the older `anon` key, which is a JWT that names its role."""
    if re.fullmatch(r"sb_publishable_[\w-]{20,}", value, re.A):
        return True
    try:
        body = value.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))["role"] == "anon"
    except (IndexError, KeyError, TypeError, ValueError):
        return False


def build(target: Path, url: str, key: str, repository: str, local: bool = False) -> list[str]:
    if not re.fullmatch(r"https://[a-z0-9]{15,30}\.supabase\.co", url) and not (
        local and re.fullmatch(r"http://127\.0\.0\.1:\d+", url)
    ):
        raise ValueError("PROJECT_ADDRESS_MISSING")
    if not key:
        raise ValueError("SUPABASE_PUBLISHABLE_KEY_MISSING")
    if not public_key(key):
        raise ValueError("NOT_A_PUBLIC_KEY")
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(SOURCE, target)
    files = sorted(p for p in target.rglob("*") if p.is_file())
    names = [p.relative_to(target).as_posix() for p in files]
    values = {"__SUPABASE_URL__": url, "__PUBLISHABLE_KEY__": key, "__REPOSITORY__": repository}
    digest = hashlib.sha256("|".join(values.values()).encode() + b"".join(p.read_bytes() for p in files))
    values["__BUILD__"] = digest.hexdigest()[:8]
    values["__FILES__"] = json.dumps(["./", *(n for n in names if n != "sw.js")])
    for path in files:
        raw = path.read_bytes()
        if path.suffix != ".png":
            for name, value in values.items():
                raw = raw.replace(name.encode(), value.encode())
            path.write_bytes(raw)
        if SECRET.search(raw) or re.search(rb"__[A-Z_]{4,}__", raw):
            shutil.rmtree(target)
            raise ValueError("BUILD_NOT_CLEAN")
    return names


def main() -> int:
    try:
        names = build(
            Path(sys.argv[1]),
            Settings().supabase_url,
            os.environ.get("SUPABASE_PUBLISHABLE_KEY", "").strip(),
            os.environ.get("GITHUB_REPOSITORY", "givinghand/aky-job-engine-v4"),
        )
    except ValueError as exc:
        print(json.dumps({"dashboard": str(exc)}))
        return 1
    print(json.dumps({"dashboard": "BUILT", "files": len(names)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
