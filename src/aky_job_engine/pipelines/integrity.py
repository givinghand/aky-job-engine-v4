"""Reads every document on offer back from the store and says whether it belongs to its posting.

The run log is public, so the return value holds counts only. The list per posting goes into the private bucket."""

from __future__ import annotations

import hashlib
import io
import json
import re
from collections import defaultdict
from difflib import SequenceMatcher
from typing import Any

from pypdf import PdfReader

from ..adapters import documents as docs
from ..adapters.storage import Storage
from ..database import Conn
from ..settings import Settings
from . import compose, cv_score, validate
from .letters import MECHANICAL, place_of, quality
from .requirements import extract

REPORT = "reports/document_integrity_audit.json"
WORDS = (300, 450)
# every open posting the owner can still apply to, with the newest pack that is on offer
OFFERED = """select a.job_id, j.title, j.description, j.location, c.legal_name as company, v.id as variant, v.version, v.storage_keys,
       v.file_hashes, v.master_sha256, v.letter_text, v.letter_language, v.created_at,
       coalesce(sc.role_family, 'PROJECT_CONTROLS_PMO') as role_family
    from assisted_jobs() a join job_postings j on j.id = a.job_id join companies c on c.id = j.company_id
    left join lateral (select * from cv_variants x where x.job_id = a.job_id and x.passed and x.files_deleted_at is null
      and x.storage_keys <> '{}' order by x.version desc limit 1) v on true
    left join lateral (select role_family from job_scores where job_id = j.id order by evaluated_at desc, id desc limit 1) sc on true
    where a.application_status = 'NOT_APPLIED' order by a.job_id"""


def _flat(text: str) -> str:
    return re.sub(r"\W+", "", text.casefold())


def _same(found: dict[str, list[tuple[int, str]]]) -> dict[str, int]:
    """Groups of postings with one content. Postings whose own text is the same may share it; others may not."""
    shared = [g for g in found.values() if len(g) > 1]
    differing = [g for g in shared if len({d for _, d in g}) > 1]
    return {
        "groups": len(shared),
        "postings": sum(map(len, shared)),
        "groups_with_different_postings": len(differing),
        "postings_in_them": sum(map(len, differing)),
    }


def _why(found: dict[str, list[tuple[int, str]]], seen: dict[int, dict[str, Any]]) -> list[dict[str, Any]]:
    """For postings that differ and still share a document: how far apart the postings really are. Numbers only."""
    out = []
    for group in found.values():
        if len({d for _, d in group}) < 2:
            continue
        rows = [seen[j] for j, _ in group]
        first = rows[0]
        out.append(
            {
                "jobs": [j for j, _ in group],
                "same_title_shown": len({r["shown"] for r in rows}) == 1,
                "same_location": len({r["location"] for r in rows}) == 1,
                "places_named": len({place_of(r["location"]) for r in rows} - {""}),
                "same_requirements": len({r["wanted"] for r in rows}) == 1,
                "posting_likeness": round(
                    min(
                        SequenceMatcher(None, first["posting"], r["posting"], autojunk=False).ratio() for r in rows[1:]
                    ),
                    2,
                ),
            }
        )
    return out


def _spread(got: list[int]) -> dict[str, int]:
    if not got:
        return {}
    return {
        "lowest": min(got),
        "average": round(sum(got) / len(got)),
        "highest": max(got),
        "under_70": sum(x < 70 for x in got),
        "90_or_more": sum(x >= 90 for x in got),
    }


def run(conn: Conn, s: Settings, store: Storage) -> dict[str, Any]:
    master = validate.master_hash()
    bad: dict[str, int] = defaultdict(int)
    same: dict[str, dict[str, list[tuple[int, str]]]] = {
        k: defaultdict(list) for k in ("cv", "letter", "cv_text", "letter_text")
    }
    entries = []
    seen: dict[int, dict[str, Any]] = {}
    open_postings = offered = 0
    for row in conn.execute(OFFERED).fetchall():
        open_postings += 1
        job, title, posting = row["job_id"], row["title"], row["description"] or ""
        if row["variant"] is None:
            entries.append({"job_id": job, "company": row["company"], "title": title, "status": "NO_DOCUMENT"})
            continue
        offered += 1
        problems: list[str] = []
        shown = compose.target_title(title)
        body = hashlib.sha256(f"{shown}\n{posting}".encode()).hexdigest()
        keys, hashes, raws = row["storage_keys"], row["file_hashes"] or {}, {}
        req = extract(title, posting)
        seen[job] = {
            "shown": shown,
            "posting": posting,
            "location": row["location"] or "",
            "wanted": json.dumps([sorted(req.matched), sorted(req.gaps)]),
        }
        for kind in ("cv_pdf", "cover_letter_pdf"):
            path = keys.get(kind, "")
            if not path.startswith(f"jobs/{job}/v{row['version']}/"):
                problems.append("PATH_OF_ANOTHER_POSTING")
            if f"_J{job}_" not in path.rsplit("/", 1)[-1]:
                problems.append("FILE_NAME_WITHOUT_POSTING_NUMBER")
            try:
                raw = store.get(path)
            except Exception:  # noqa: BLE001 - any failure to read means the file is not there to hand out
                problems.append("FILE_MISSING")
                continue
            if not raw.startswith(b"%PDF-") or hashlib.sha256(raw).hexdigest() != hashes.get(kind):
                problems.append("FINGERPRINT_MISMATCH")
                continue
            raws[kind] = raw
            same["cv" if kind == "cv_pdf" else "letter"][hashes[kind]].append((job, body))
        if row["master_sha256"] != master:
            problems.append("BUILT_FROM_ANOTHER_BASE_CV")
        if cv := raws.get("cv_pdf"):
            text = docs.pdf_text(cv)
            summary = compose.cv(row["role_family"], req, s, title, posting).summary
            if len(PdfReader(io.BytesIO(cv)).pages) != 3:
                problems.append("CV_NOT_THREE_PAGES")
            if "mastercurriculum" in _flat(text):
                problems.append("CV_SAYS_MASTER")
            if _flat(summary) not in _flat(text):
                problems.append("BASE_SUMMARY_CHANGED")
            if _flat(shown) not in _flat(text):
                problems.append("CV_WITHOUT_ITS_TITLE")
            same["cv_text"][hashlib.sha256(_flat(text).replace(_flat(shown), "").encode()).hexdigest()].append(
                (job, body)
            )
        if note := raws.get("cover_letter_pdf"):
            text = docs.pdf_text(note)
            if len(PdfReader(io.BytesIO(note)).pages) != 1:
                problems.append("LETTER_NOT_ONE_PAGE")
            if _flat(row["company"]) not in _flat(text):
                problems.append("LETTER_WITHOUT_ITS_COMPANY")
            if _flat(shown) not in _flat(text):
                problems.append("LETTER_WITHOUT_ITS_TITLE")
        letter = row["letter_text"] or ""
        doc = compose.cv(row["role_family"], req, s, title, posting)
        scores: dict[str, Any] = {"cv": cv_score.score(doc, req, f"{title}\n{posting}", problems)}
        if letter:
            language = row["letter_language"] or "en"
            scores["letter"] = quality(letter, row["company"], shown, req, language, f"{title}\n{posting}")
        if not letter:
            problems.append("NO_LETTER_TEXT")
        else:
            if not WORDS[0] <= len(letter.split()) <= WORDS[1]:
                problems.append("LETTER_LENGTH_OUTSIDE_300_450")
            if any(p in letter.casefold() for p in MECHANICAL):
                problems.append("LETTER_MECHANICAL_PHRASE")
            bare = _flat(letter).replace(_flat(shown), "").replace(_flat(row["company"]), "")
            same["letter_text"][hashlib.sha256(bare.encode()).hexdigest()].append((job, body))
        for code in set(problems):
            bad[code] += 1
        entries.append(
            {
                "job_id": job,
                "company": row["company"],
                "title": title,
                "document_id": row["variant"],
                "version": row["version"],
                "paths": {k: keys.get(k) for k in ("cv_pdf", "cover_letter_pdf")},
                "sha256": {k: hashes.get(k) for k in ("cv_pdf", "cover_letter_pdf")},
                "built_at": row["created_at"].isoformat(),
                "letter_words": len(letter.split()),
                "scores": scores,
                "status": "OK" if not problems else "FAILED",
                "problems": sorted(set(problems)),
            }
        )
    counts = {
        "open_not_applied": open_postings,
        "with_documents": offered,
        "without_documents": open_postings - offered,
        "without_documents_jobs": [e["job_id"] for e in entries if e["status"] == "NO_DOCUMENT"],
        "failed": sum(e["status"] == "FAILED" for e in entries),
        "problems": dict(sorted(bad.items())),
        "identical": {k: _same(v) for k, v in same.items()},
        "shared_by_different_postings": _why(same["letter_text"], seen),
        "cv_shared_by_different_postings": _why(same["cv_text"], seen),
        "scores": {
            k: _spread([e["scores"][k]["score"] for e in entries if k in e.get("scores", {})]) for k in ("cv", "letter")
        },
    }
    report = json.dumps({"counts": counts, "postings": entries}, ensure_ascii=False, indent=1)
    store.put(REPORT, report.encode(), "application/json")
    return counts
