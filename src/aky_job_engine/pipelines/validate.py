"""The quality gate. A document with one unsupported number, title or date does not leave the engine."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from ..models import CvDoc, Line
from ..settings import config, data
from .compose import facts, missing_terms, squash, target_title, upper

STATIC_IDS = {"salutation", "closing", "education", "tools", "location", "competencies", "background"}
_NUM = re.compile(r"\d+(?:[.,]\d+)*")


def numbers(text: str) -> set[str]:
    return set(_NUM.findall(re.sub(r"\bP6\b|SAP2000|AS/RS", "", text)))


def _support(ids: list[str]) -> str:
    bank, p = facts(), data("career_profile")
    static = {
        "education": " ".join(p["education"]),
        "tools": p["systems"][1],
        "location": p["location"],
        "salutation": "",
        "competencies": " ".join(i for g in p["competencies"].values() for i in g),
        "background": " ".join(str(data("writing")["mail"].get(k, "")) for k in ("background_en", "background_tr")),
        "closing": p["name"],
    }
    return " ".join(
        static[i] if i in static else f"{bank[i].get('heading', '')} {bank[i]['text']} {bank[i].get('letter', '')}"
        for i in ids
    )


def line_errors(line: Line, context: str = "") -> list[str]:
    """`context` is text the posting itself supplied (role title, company), which may hold numbers of its own."""
    bank = facts()
    if not line.fact_ids:
        return ["NO_FACT"]
    if any(i not in bank and i not in STATIC_IDS for i in line.fact_ids):
        return ["UNKNOWN_FACT"]
    errors = []
    full = f"{line.heading} {line.text}"
    if numbers(full.replace(context, "") if context else full) - numbers(_support(line.fact_ids)) - numbers(context):
        errors.append("UNSUPPORTED_NUMBER")
    if any(
        re.search(p, full.replace(context, "") if context else full, re.I) for p in data("writing")["forbidden_claims"]
    ):
        errors.append("FORBIDDEN_CLAIM")
    owners = {f["employer"] for f in bank.values() if f.get("employer")}
    for owner in owners:
        if (
            owner in full
            and owner not in _support(line.fact_ids)
            and owner not in {bank[i].get("employer") for i in line.fact_ids if i in bank}
        ):
            errors.append("WRONG_EMPLOYER")
    return errors


def master_errors(doc: CvDoc) -> list[str]:
    """V18 has to be in the document complete and unchanged. Order is free, wording is not."""
    p, bank = data("career_profile"), facts()

    def bullets(role: str | None, kind: str) -> list[tuple[str, str]]:
        return sorted((f["heading"], f["text"]) for f in bank.values() if f["type"] == kind and f.get("role") == role)

    def said(lines: list[Line]) -> list[tuple[str, str]]:
        return sorted((x.heading, x.text) for x in lines)

    errors = []
    if (doc.name, doc.headline, doc.summary, doc.footer) != (p["name"], p["headline"], p["summary"], p["footer"]):
        errors.append("MASTER_TEXT_CHANGED")
    if [(r.title, r.dates, r.line) for r in doc.roles] != [(r["title"], r["dates"], r["line"]) for r in p["roles"]]:
        errors.append("ROLE_HEADER_CHANGED")
    elif any(said(r.bullets) != bullets(x["id"], "bullet") for r, x in zip(doc.roles, p["roles"], strict=True)):
        errors.append("BULLETS_CHANGED")
    if said(doc.impacts) != bullets(None, "impact"):
        errors.append("IMPACT_CHANGED")
    if doc.education != p["education"] or any(
        list(getattr(doc, k)) != p[k] for k in ("credentials", "systems", "languages", "initiative")
    ):
        errors.append("CREDENTIALS_CHANGED")
    if {k: sorted(v) for k, v in doc.competencies} != {k: sorted(v) for k, v in p["competencies"].items()}:
        errors.append("COMPETENCIES_CHANGED")
    if sorted(t for row in doc.cover_focus for t in row) != sorted(t for row in p["cover_focus"] for t in row):
        errors.append("COVER_CHANGED")
    return errors


def master_hash() -> str:
    """Fingerprint of the V18 text the engine works from. Compared with the lock of the profile, see pipelines/profile.py."""
    p = data("career_profile")
    keep = {k: v for k, v in p.items() if k not in ("links", "initiative_links", "source_ref")}
    keep["roles"] = [[r["title"], r["dates"], r["line"]] for r in p["roles"]]
    lines = [
        [f.get("heading"), f["text"]]
        for f in data("achievements")
        if f["type"] in ("impact", "bullet") and not f.get("figure")
    ]
    return hashlib.sha256(json.dumps([keep, lines], ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def added_errors(doc: CvDoc, title: str, text: str) -> list[str]:
    """What stands on top of V18: only the posting's title and dictionary terms, and all of those."""
    grouped, alone = missing_terms(title, text)
    want = {list(data("career_profile")["competencies"])[i]: terms for i, terms in grouped.items()}
    errors = [] if (doc.added, doc.focus_terms) == (want, alone) else ["TERMS_CHANGED"]
    if doc.target not in ("", target_title(title)) or squash(target_title(title)) not in squash(
        f"{doc.target} {doc.headline}"
    ):
        errors.append("TITLE_MISSING")
    return errors


def document(doc: CvDoc, letter: list[Line], title: str, text: str, company: str) -> dict[str, Any]:
    policy = config("policy")
    errors = master_errors(doc) + added_errors(doc, title, text)
    for x in doc.role_note:
        found = min((line_errors(x, c) for c in (f"{title} role at {company}", title, company)), key=len)
        errors += found
    bad = 0
    for x in letter:
        found = min((line_errors(x, c) for c in (f"{title} role at {company}", title, company)), key=len)
        errors += found
        bad += bool(found)
    words = sum(len(x.text.split()) for x in letter)
    if not 130 <= words <= 600:
        errors.append("LETTER_LENGTH")
    coverage = 1 - bad / len(letter)
    return {
        "fact_coverage": round(coverage, 3),
        "letter_words": words,
        "errors": sorted(set(errors)),
        "passed": not errors and coverage >= policy["min_fact_coverage"],
    }


def flat(doc: CvDoc) -> list[str]:
    """Every piece of body text that must be readable in the finished files."""
    out = [doc.name, doc.headline, *doc.summary.split("**"), *doc.education, *(c[0] for c in doc.contact)]
    out += [upper(doc.target), doc.target] if doc.target else []
    out += [x for pair in (doc.credentials, doc.systems, doc.languages, doc.initiative) for x in pair]
    out += [t for b in doc.impacts for t in (b.heading, b.text)]
    for name, items in doc.competencies:
        out += [name, *items, *doc.added.get(name, [])]
    out += doc.focus_terms
    out += [x.text for x in doc.role_note]
    for r in doc.roles:
        out += [r.title, r.dates, r.line] + [t for b in r.bullets for t in (b.heading, b.text)]
    return [x.strip() for x in out if x.strip()]
