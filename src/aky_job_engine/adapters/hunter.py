from __future__ import annotations

import re
from dataclasses import dataclass

import httpx

from ..settings import Settings

RELEVANT = [
    (3, r"talent|recruit|people|human resources|\bhr\b|insan kaynak|\bik\b"),
    (3, r"project controls|commercial (manager|director)|contracts (manager|director)"),
    (
        2,
        r"head of (commercial|contracts|projects|planning)|planning (manager|director)|project (director|manager)|general manager|genel m[üu]d[üu]r|proje m[üu]d[üu]r",
    ),
]


class HunterError(RuntimeError):
    pass


@dataclass
class Found:
    email: str
    name: str
    role: str
    confidence: float
    source_url: str
    rank: int

    @property
    def recruiter(self) -> bool:
        return bool(re.search(RELEVANT[0][1], self.role, re.I))


def search(s: Settings, domain: str | None, client: httpx.Client | None = None, company: str = "") -> list[Found]:
    """Published work addresses that Hunter reports as deliverable. Guessed addresses are never returned."""
    c = client or httpx.Client(timeout=30)
    r = c.get(
        "https://api.hunter.io/v2/domain-search",
        params={**({"domain": domain} if domain else {"company": company}), "type": "personal", "limit": 10},
        headers={"X-API-KEY": s.hunter_key},
    )
    if r.status_code != 200:
        raise HunterError(f"HUNTER_HTTP_{r.status_code}")
    data = r.json()["data"]
    if not domain:  # looked up by name: use it only if the answer is about that very company
        a, b = (re.sub(r"[^a-z0-9]", "", x.lower()) for x in (company, data.get("organization") or ""))
        if min(len(a), len(b)) < 3 or not (a.startswith(b) or b.startswith(a)):
            return []
        domain = data["domain"]
    out = []
    for e in data["emails"]:
        role = e.get("position") or ""
        rank = max((w for w, p in RELEVANT if re.search(p, role, re.I)), default=0)
        sources = e.get("sources") or []
        valid = (e.get("verification") or {}).get("status") == "valid"
        if rank and valid and sources and e["value"].lower().endswith("@" + domain.lower()):
            name = " ".join(x for x in (e.get("first_name"), e.get("last_name")) if x)
            out.append(Found(e["value"], name, role, e.get("confidence", 0) / 100, sources[0].get("uri", ""), rank))
    return sorted(out, key=lambda f: (-f.rank, -f.confidence))
