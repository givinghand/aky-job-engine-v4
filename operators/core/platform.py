"""Motor B: what the platform agent does besides applying. Hands postings in, asks for their documents, collects them.

Postings come from files that the agent or the owner wrote from content they were allowed to read. Nothing here opens a
job platform. Documents go to a folder outside the repository and are checked against their SHA-256. What is printed are
numbers, job ids and codes; the manifest beside the documents carries the rest and stays on the machine.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections import Counter
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .bridge_client import BridgeError, OperatorBridgeClient

REQUIRED = ("source", "external_id", "employer", "title", "location", "url", "full_text", "requirements", "language",
            "assessment", "application_channel")  # fmt: skip
SOURCES = ("linkedin", "kariyer.net", "indeed", "glassdoor", "company_site", "other")
PER_CALL, BYTES_PER_CALL = 20, 150_000  # the bridge takes at most 200 000 bytes
WORKING = ("DISCOVERED", "JD_READY", "CV_REQUESTED", "CV_GENERATING")
REPOSITORY = Path(__file__).resolve().parents[2]


def read_postings(path: Path) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """A file, or every *.json of a folder: one posting, a list, or {"items": [...]}. Returns (usable, refused)."""
    files = sorted(path.glob("*.json")) if path.is_dir() else [path]
    good: list[dict[str, Any]] = []
    bad: list[dict[str, str]] = []
    for f in files:
        try:
            doc = json.loads(f.read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            bad.append({"file": f.name, "error": "NOT_READABLE_JSON"})
            continue
        rows = doc.get("items", [doc]) if isinstance(doc, dict) else doc
        for n, row in enumerate(rows if isinstance(rows, list) else [rows]):
            if not isinstance(row, dict):
                bad.append({"file": f.name, "error": "NOT_A_POSTING"})
                continue
            item = {k: v for k, v in row.items() if k in (*REQUIRED, "observed_at", "requisition_id")}
            if isinstance(item.get("requirements"), list):
                item["requirements"] = "\n".join(f"- {x}" for x in item["requirements"])
            missing = [k for k in REQUIRED if not str(item.get(k) or "").strip()]
            if missing:
                bad.append({"file": f.name, "index": str(n), "error": "MISSING_" + missing[0].upper()})
                continue
            if item["source"] not in SOURCES:
                bad.append({"file": f.name, "index": str(n), "error": "BAD_SOURCE"})
                continue
            item.setdefault("observed_at", datetime.fromtimestamp(f.stat().st_mtime, UTC).isoformat())
            good.append(item)
    return good, bad


def chunks(items: list[dict[str, Any]]) -> Iterator[list[dict[str, Any]]]:
    part: list[dict[str, Any]] = []
    size = 0
    for item in items:
        n = len(json.dumps(item))
        if part and (len(part) >= PER_CALL or size + n > BYTES_PER_CALL):
            yield part
            part, size = [], 0
        part.append(item)
        size += n
    if part:
        yield part


def intake(bridge: OperatorBridgeClient, path: Path) -> dict[str, Any]:
    items, bad = read_postings(path)
    accepted, refused, runs = 0, list(bad), set()
    for part in chunks(items):
        # The same postings give the same key, so a repeated call is answered without writing twice.
        answer = bridge.intake_batch(part, hashlib.sha256(json.dumps(part, sort_keys=True).encode()).hexdigest())
        runs.add(answer.get("run", ""))
        for r in answer["items"]:
            if r["state"] == "ACCEPTED":
                accepted += 1
            else:
                refused.append({"external_id": str(part[r["index"]]["external_id"]), "error": r["error"]})
    return {"accepted": accepted, "refused": refused, "engine_run": sorted(runs)}


def deliver(bridge: OperatorBridgeClient, jobs: list[int], out: Path) -> dict[str, Any]:
    """Downloads the four documents of every job into out/job_<id>_r<revision>/ and checks their hashes."""
    from .paths import is_inside_onedrive

    out = out.expanduser().resolve()
    if out == REPOSITORY or out.is_relative_to(REPOSITORY):
        raise ValueError("Documents never go into the repository; pick a folder outside it")
    if is_inside_onedrive(out):
        raise ValueError("Documents never go into a OneDrive sync folder; pick a local private folder")
    out.mkdir(parents=True, exist_ok=True, mode=0o700)
    done: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    for job in jobs:
        try:
            pack, files = bridge.documents(job)
            folder = out / f"job_{job}_r{pack['revision']}"
            folder.mkdir(exist_ok=True, mode=0o700)
            for f in files:
                (folder / Path(f.name).name).write_bytes(bridge.download_pack_file(f))
            manifest = {k: pack[k] for k in ("job_id", "revision", "cv_version", "master", "content_hash", "apply_url", "channel", "state")}  # fmt: skip
            manifest["files"] = [{"kind": f.kind, "name": Path(f.name).name, "sha256": f.sha256} for f in files]
            (folder / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
            done.append({"job_id": job, "revision": pack["revision"], "files": len(files)})
        except BridgeError as exc:
            failed.append({"job_id": job, "error": exc.code})
    return {"folder": str(out), "packages": done, "failed": failed}


def waiting(item: dict[str, Any]) -> bool:
    """The engine still has something to do with this posting."""
    if item.get("error"):
        return False
    return item["state"] in WORKING or (item["state"] == "SCORED" and item.get("decision") == "SHORTLISTED")


def collect(
    bridge: OperatorBridgeClient,
    out: Path,
    wait_minutes: float,
    should_stop: Callable[[], str | None] = lambda: None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Asks for the documents of what is eligible, waits for the engine and takes what is ready."""
    started = clock()
    asked: set[int] = set()
    while True:
        items = bridge.flow()
        ask = sorted(
            {
                i["job_id"]
                for i in items
                if i["job_id"] and i["state"] == "SCORED" and i.get("decision") == "SHORTLISTED"
            }
            - asked
        )
        if ask:
            bridge.request_documents(ask[:50])
            asked.update(ask[:50])
        pending = sum(waiting(i) for i in items)
        if not pending or should_stop() or clock() - started >= wait_minutes * 60:
            break
        sleep(45)
    ready = sorted({i["job_id"] for i in items if i["job_id"] and i.get("package_ready")})
    return {
        "states": dict(Counter(i["state"] for i in items)),
        "pending": pending,
        "asked": len(asked),
        "owner_decides": sorted(i["job_id"] for i in items if i.get("decision") == "REVIEW_REQUIRED"),
        "manual_handoff": sorted(i["job_id"] for i in items if i["state"] == "MANUAL_HANDOFF"),
        "delivery": deliver(bridge, ready, out),
    }
