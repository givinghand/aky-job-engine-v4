"""AKY's own measure of a tailored CV against its posting, out of 100. It is not an employer's or an ATS's score.

The record itself is the same in every CV, so the measure looks at what the posting changes: what leads, what is named
and what the record cannot show."""

from __future__ import annotations

import re
from typing import Any

from ..models import CvDoc
from . import compose
from .requirements import SKILLS, Requirements

WEIGHTS = {"requirements": 25, "selection": 20, "summary": 15, "order": 10, "ats": 10, "language": 10, "file": 10}


def score(doc: CvDoc, req: Requirements, posting: str, errors: list[str], over_budget: bool = False) -> dict[str, Any]:
    wanted = [*req.matched, *req.gaps]
    top = req.matched[:3]
    facts = compose.facts()
    # the first things a reader meets: the added lines, the first two results and the first two bullets of each post
    head = [*doc.role_note, *doc.impacts[:2], *(b for r in doc.roles for b in r.bullets[:2])]
    tags = {t for x in head for i in x.fact_ids if i in facts for t in facts[i]["tags"]}
    note = " ".join(x.text for x in doc.role_note)
    first = " ".join(doc.competencies[0][1]) if doc.competencies else ""
    parts = {
        "requirements": round(25 * len(req.matched) / len(wanted)) if wanted else 12,
        "selection": round(20 * sum(bool(tags & set(SKILLS[k][2])) for k in top) / len(top)) if top else 8,
        "summary": (8 if doc.role_note else 0) + (7 if len(doc.role_note) > 1 else 0),
        "order": 10 if any(re.search(SKILLS[k][0], first, re.I) for k in req.matched) else 4,
        "ats": 10 if not doc.focus_terms else max(4, 10 - len(doc.focus_terms)),
        "language": 4 if compose.is_turkish(posting) else 10,
        "file": 0 if errors else 7 if over_budget else 10,
    }
    total = sum(parts.values())
    # a gate: a file that fails its checks, or a CV that says nothing for this posting, is never a good one
    if errors or not note:
        total = min(total, 60)
    return {"score": total, "parts": parts}
