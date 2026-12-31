"""What a posting asks for, matched against what the fact bank supports."""

from __future__ import annotations

import re
from dataclasses import dataclass

# key: (pattern in the posting, label used in documents, supporting fact tags). No tags = the candidate has no recorded evidence.
SKILLS: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "p6": (r"primavera|\bp6\b", "Primavera P6 scheduling", ("p6",)),
    "msproject": (r"ms project|microsoft project", "MS Project", ("schedule",)),
    "schedule": (
        r"schedul|programme management|critical path|look-?ahead|baseline",
        "project scheduling",
        ("schedule", "p6"),
    ),
    "evm": (r"earned value|\bevm\b", "earned value management", ("evm",)),
    "cost": (r"cost (control|manag|report|engineer|track|monitor|forecast)|budget", "cost control", ("cost", "budget")),
    "value": (r"value engineering|cost (saving|reduction|optimi)", "value engineering", ("value",)),
    "forecast": (r"forecast|cash ?flow", "forecasting and cash flow", ("forecast", "cashflow")),
    "change": (r"change (order|control|management|request)|variation", "change management", ("change",)),
    "claims": (r"\bclaims?\b|dispute|extension of time|\beot\b", "claims management", ("claims",)),
    "contract": (
        r"contract (administration|management|negotiat|terms|review)|commercial terms|subcontract agreement",
        "contract review",
        ("contract",),
    ),
    "commercial": (r"\bcommercial\b", "commercial management", ("commercial",)),
    "tender": (r"\btender|\bbids?\b|proposal|\brfp\b|\brfq\b|bid level", "tender and bid evaluation", ("tender",)),
    "procurement": (r"procure|purchas|vendor|supplier|supply chain", "procurement interfaces", ("procurement",)),
    "subcontract": (
        r"subcontract|contractor manag|contractor performance",
        "subcontractor management",
        ("subcontract",),
    ),
    "risk": (r"\brisks?\b", "risk management", ("risk",)),
    "kpi": (r"\bkpis?\b|performance (metric|indicator|measur)", "KPI tracking", ("kpi",)),
    "reporting": (r"report(s|ing)|dashboard", "executive reporting", ("reporting",)),
    "stakeholder": (
        r"stakeholder|cross-functional|client-facing",
        "stakeholder management",
        ("stakeholder", "commercial"),
    ),
    "sap": (r"\bsap\b|\berp\b", "SAP ERP", ("sap",)),
    "bim": (r"\bbim\b|revit|navisworks", "BIM-based checks", ("bim",)),
    "procore": (r"procore", "Procore", ("procore",)),
    "automation": (
        r"automated|as/rs|robotic|intralogistic|conveyor|automation",
        "automation package interfaces",
        ("automation",),
    ),
    "quality": (r"\bqa/?qc\b|quality (assurance|control|management)|\bncr\b", "quality documentation", ("quality",)),
    "powerbi": (r"power ?bi", "Power BI", ("reporting",)),
    "fidic": (r"\bfidic\b|\bnec[34]?\b|\bjct\b", "FIDIC/NEC/JCT contract forms", ()),
    "aace": (r"\baace\b|\bpsp\b|\bccp\b|\bcost professional\b", "AACE certification", ()),
    "pmp": (r"\bpmp\b", "PMP certification", ()),
    "pe": (r"professional engineer|\bp\.?e\.? licen|chartered", "chartered or licensed engineer status", ()),
    "tilos": (
        r"\btilos\b|\baconex\b|\becosys\b|\bprism\b|\bunifier\b|\bcostx\b",
        "Aconex/EcoSys/Unifier-type systems",
        (),
    ),
}


@dataclass(frozen=True)
class Requirements:
    matched: tuple[str, ...]  # most mentioned first
    gaps: tuple[str, ...]
    tag_weight: dict[str, float]


def extract(title: str, text: str) -> Requirements:
    found: dict[str, float] = {}
    for key, (pattern, _, _) in SKILLS.items():
        n = len(re.findall(pattern, text, re.I)) + 4 * len(re.findall(pattern, title, re.I))
        if n:
            found[key] = min(n, 8)
    order = sorted(found, key=lambda k: (-found[k], k))
    weight: dict[str, float] = {}
    for key in order:
        for tag in SKILLS[key][2]:
            weight[tag] = weight.get(tag, 0) + found[key]
    return Requirements(tuple(k for k in order if SKILLS[k][2]), tuple(k for k in order if not SKILLS[k][2]), weight)
