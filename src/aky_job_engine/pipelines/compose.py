"""Builds the CV of one posting on top of the unchanged V18 master, and the cover letter from approved facts."""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from typing import Any

from ..models import CvDoc, Line, Role
from ..settings import Settings, config, data
from . import strategy
from .requirements import SKILLS, Requirements

FAMILY_TAGS = {
    "PROJECT_CONTROLS_PMO": ("controls", "evm", "schedule", "change"),
    "COST_VALUE_ENGINEERING": ("cost", "value", "budget"),
    "CONTRACTS_COMMERCIAL": ("contract", "commercial", "claims", "subcontract"),
    "TENDER_BID_MANAGEMENT": ("tender", "commercial", "risk"),
    "TECHNICAL_ADVISORY_EPCM": ("schedule", "p6", "reporting", "design"),
}


def facts() -> dict[str, dict[str, Any]]:
    use_figures = config("policy")["include_commercial_figures"]
    return {f["fact_id"]: f for f in data("achievements") if use_figures or not f.get("figure")}


def relevance(fact: dict[str, Any], req: Requirements, family: str) -> float:
    return sum(req.tag_weight.get(t, 0) for t in fact["tags"]) / max(1, len(fact["tags"])) ** 0.5 + 3 * len(
        set(fact["tags"]) & set(FAMILY_TAGS[family])
    )


def track_weight(fact: dict[str, Any], track: strategy.Track | None) -> float:
    """The first tag of a track counts most."""
    if not track:
        return 0.0
    tags = set(fact["tags"])
    return float(sum(len(track.tags) - i for i, t in enumerate(track.tags) if t in tags))


def _long_words(text: str) -> set[str]:
    return set(re.findall(r"[a-zçğıöşü]{5,}", text.lower()))


_MANAGES = re.compile(r"manager|director|head of|\blead\b|\bchief\b|m[üu]d[üu]r|direkt[öo]r|[şs]efi?\b", re.I)
_LED = re.compile(r"\b(led|managed|directed|headed|oversaw|coordinated|team)\b", re.I)


def posting_weight(items: list[dict[str, Any]], title: str, text: str) -> dict[str, float]:
    """What this one posting adds to the order: the words it shares with a fact (a word that few facts use counts for
    more), and for a post that leads people the facts where the candidate did. Two postings of the same kind of work
    differ here."""
    if not title and not text:
        return {}
    posting = _long_words(f"{title}\n{text}")
    words = {f["fact_id"]: _long_words(str(f["text"])) for f in items}
    used = Counter(w for got in words.values() for w in got)
    leads = bool(_MANAGES.search(title.replace("İ", "i")))
    return {
        f["fact_id"]: 4 * sum(1 / used[w] for w in words[f["fact_id"]] & posting)
        + (4 if leads and _LED.search(str(f["text"])) else 0)
        for f in items
    }


def _ranked(
    items: list[dict[str, Any]],
    req: Requirements,
    family: str,
    track: strategy.Track | None = None,
    posting: tuple[str, str] = ("", ""),
) -> list[dict[str, Any]]:
    own = posting_weight(items, *posting)
    return sorted(
        items,
        key=lambda f: (
            -relevance(f, req, family) - 2 * track_weight(f, track) - own.get(f["fact_id"], 0),
            f["fact_id"],
        ),
    )


# The CV's bullets start with a past tense verb; those read as a first person sentence with "I" in front.
_VERB = re.compile(r"^(?:[A-Z][a-z]+ed|Led|Built|Ran|Kept|Wrote|Oversaw|Drove|Set)\b")


def sentence(fact: dict[str, Any]) -> str:
    """One fact as a first person sentence, in English."""
    if fact.get("letter"):
        return str(fact["letter"])
    text, employer = str(fact["text"]).strip(), fact.get("employer")
    at = employer if employer and employer not in text else None
    if _VERB.match(text):
        low = text[:1].lower() + text[1:]
        return f"At {at} I {low}" if at else f"I {low}"
    head = str(fact.get("heading") or "").strip()
    lead = " at ".join(x for x in (head, at) if x)
    return f"{lead}: {text}" if lead else text


TOOLS = (
    ("p6", "Primavera P6", "Oracle Primavera P6"),
    ("msproject", "MS Project", "Microsoft Project"),
    ("powerbi", "Power BI", "Power BI"),
    ("reporting", "Power BI", "Power BI"),
    ("sap", "SAP ERP", "SAP ERP"),
    ("bim", "Revit", "Revit"),
    ("bim", "Navisworks", "Navisworks"),
    ("procore", "Procore", "Procore"),
)


def tools_for(req: Requirements) -> list[str]:
    """Tools of the CV's own systems line that the posting asks about, most asked first."""
    have = data("career_profile")["systems"][1].lower()
    out: list[str] = []
    for key in req.matched:
        out += [name for k, name, seen in TOOLS if k == key and seen.lower() in have and name not in out]
    return out[:4]


def role_note(
    req: Requirements, family: str, track: strategy.Track, posting: tuple[str, str] = ("", ""), count: int = 2
) -> list[Line]:
    """The part of the summary written for this posting: the facts of the record closest to it, and its tools."""
    pool = [f for f in facts().values() if f["type"] in ("bullet", "impact")]
    picked: list[dict[str, Any]] = []
    for f in _ranked(pool, req, family, track, posting):
        if len(picked) == count:
            break
        if all(f.get("employer") != g.get("employer") for g in picked):
            picked.append(f)
    if not picked:
        return []
    said = " ".join(sentence(f) for f in picked)
    out = [Line(f"Closest record for this {track.name_en} role: {said}", [f["fact_id"] for f in picked])]
    tools = tools_for(req)
    if tools:
        out.append(Line(f"Tools this posting names that I use: {', '.join(tools)}.", ["tools"]))
    return out


def _line(f: dict[str, Any], text: str | None = None) -> Line:
    return Line(text or f["text"], [f["fact_id"]], f.get("heading", ""))


def _labels(keys: tuple[str, ...]) -> str:
    names = [SKILLS[k][1] for k in keys]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _supporting(keys: tuple[str, ...], bank: dict[str, dict[str, Any]]) -> list[str]:
    tags = {t for k in keys for t in SKILLS[k][2]}
    return [f["fact_id"] for f in bank.values() if tags & set(f["tags"])]


FOCUS_HEADING = "Role Focus & Development Areas"


def squash(text: str) -> str:
    """Comparison form: spacing, hyphens and letter case do not matter, every other character does."""
    folded = unicodedata.normalize("NFC", text).replace("İ", "i").replace("I", "ı").replace("ı", "i").lower()
    return re.sub(r"[\s\u00ad-]+", "", folded)


def is_turkish(text: str) -> bool:
    return len(re.findall(r"\b(ve|için|ile|olarak|aranan|deneyim\w*|mühendis\w*|bir)\b", text.lower())) > 3


def target_title(title: str) -> str:
    """The posting's own title without the place, reference or work-mode notes boards append to it."""
    text = re.sub(r"\s*[\[(][^\])]*[\])]", " ", title)
    text = re.split(r"\s+[-–—|]\s+|,\s+(?=[A-ZÇĞİÖŞÜ])|\s*/\s*(?=(?:Remote|Hybrid|Istanbul|İstanbul)\b)", text.strip())[
        0
    ]
    return re.sub(r"\s+", " ", text).strip(" -–—|,/") or title.strip()


def upper(text: str) -> str:
    return (text.replace("i", "İ").replace("ı", "I") if re.search(r"[çğışöüÇĞİŞÖÜ]", text) else text).upper()


def master_text() -> str:
    """Every word of the V18 body, used to see which terms are already there."""
    p, bank = data("career_profile"), facts()
    parts = [p["headline"], p["summary"].replace("**", ""), *(i for g in p["competencies"].values() for i in g)]
    parts += [f"{f.get('heading', '')} {f['text']}" for f in bank.values() if f["type"] in ("impact", "bullet")]
    parts += [f"{r['title']} {r['line']}" for r in p["roles"]] + p["education"]
    return " | ".join([*parts, *p["credentials"], *p["systems"], *p["languages"], *p["initiative"]])


def missing_terms(title: str, text: str) -> tuple[dict[int, list[str]], list[str]]:
    """Terms the posting uses that V18 does not spell that way: supported ones per group, the rest on their own."""
    have, turkish = squash(master_text() + " | " + target_title(title)), is_turkish(f"{title}\n{text}")
    found: list[tuple[float, int, dict[str, Any], str]] = []
    for order, term in enumerate(config("ats_terms")["terms"]):
        n = len(re.findall(term["p"], text, re.I)) + 4 * len(re.findall(term["p"], title, re.I))
        if not n:
            continue
        label = f"{term['t']} ({term['tr']})" if turkish and term.get("tr") else term["t"]
        if squash(label) not in have:
            found.append((-min(n, 8), order, term, label))
    found.sort(key=lambda x: x[:2])
    grouped: dict[int, list[str]] = {}
    alone: list[str] = []
    for _, _, term, label in found[: config("policy")["ats_max_added_terms"]]:
        if term["g"] == "-":
            alone.append(label)
        else:
            grouped.setdefault(int(term["g"]), []).append(label)
    return grouped, alone


def cv(family: str, req: Requirements, s: Settings, title: str, text: str = "") -> CvDoc:
    """V18 word for word. Only order changes, and the posting's title and missing terms are added on top."""
    p, bank, style = data("career_profile"), facts(), data("writing")
    track = strategy.detect(title, text)
    grouped, alone = missing_terms(title, text)
    names = list(p["competencies"])
    lead = names[style["lead_group"][family]]
    patterns = [SKILLS[k][0] for k in req.matched]

    def asked(item: str) -> int:
        return sum(bool(re.search(p, item, re.I)) for p in patterns)

    # what the posting asks about comes first: the groups, and the items inside each group
    order = sorted(names, key=lambda n: (-sum(asked(i) for i in p["competencies"][n]), n != lead, names.index(n)))
    impacts = _ranked([f for f in bank.values() if f["type"] == "impact"], req, family, track, (title, text))
    roles = [
        Role(
            r["title"],
            r["dates"],
            r["line"],
            [
                _line(f)
                for f in _ranked(
                    [f for f in bank.values() if f.get("role") == r["id"]], req, family, track, (title, text)
                )
            ],
        )
        for r in p["roles"]
    ]
    contact = [(p["location"], "")]
    if s.candidate_phone:
        contact.append((s.candidate_phone, "tel:" + re.sub(r"[^\d+]", "", s.candidate_phone)))
    if s.candidate_email:
        contact.append((s.candidate_email, "mailto:" + s.candidate_email))
    contact += list(p["links"].items())
    target = target_title(title)
    if squash(target) in squash(p["headline"]):
        target = ""
    rows = [list(r) for r in p["cover_focus"]]
    word = style["cover_lead"][family]  # leads for this family; the other three keep their order and none is dropped
    first = next(r for r in rows if word in r)
    first.sort(key=lambda t: t != word)
    rows.sort(key=lambda r: r is not first)
    return CvDoc(
        name=p["name"],
        target=target,
        headline=p["headline"],
        contact=contact,
        summary=p["summary"],
        competencies=[(n, sorted(p["competencies"][n], key=lambda i: -asked(i))) for n in order],
        added={names[i]: terms for i, terms in grouped.items()},
        focus_terms=alone,
        impacts=[_line(f) for f in impacts],
        roles=roles,
        education=list(p["education"]),
        credentials=tuple(p["credentials"]),
        systems=tuple(p["systems"]),
        languages=tuple(p["languages"]),
        initiative=tuple(p["initiative"]),
        links=dict(p["initiative_links"]),
        footer=p["footer"],
        cover_focus=rows,
        role_note=role_note(req, family, track, (title, text)),
    )


def letter(company: str, title: str, family: str, req: Requirements) -> list[Line]:
    bank = facts()
    pool = _ranked([f for f in bank.values() if f.get("letter")], req, family)
    first = pool[0]
    second = next(f for f in pool[1:] if f.get("employer") != first.get("employer"))
    third = next(
        (
            f
            for f in pool[1:]
            if f["fact_id"] != second["fact_id"]
            and f.get("employer") not in (first.get("employer"), second.get("employer"))
        ),
        None,
    )
    say = data("writing")["letter"]
    top = req.matched[:3]
    ask = say["ask"].format(skills=_labels(top)) if top else ""
    focus, evidence = data("writing")["family_focus"][family]
    lines = [
        Line("Dear Hiring Team,", ["salutation"]),
        Line(
            say["opening"].format(title=title, company=company, focus=focus, ask=ask),
            ["base-experience", *evidence, *_supporting(top, bank)],
        ),
        Line(
            say["examples"].format(first=first["letter"], second=second["letter"]),
            [first["fact_id"], second["fact_id"]],
        ),
    ]
    if third:
        lines.append(Line(say["third"].format(third=third["letter"]), [third["fact_id"], "base-experience"]))
    lines += [
        Line(say["background"], ["education", "tools", "location"]),
        Line(say["close"].format(title=title), ["closing"]),
        Line(say["sign"], ["closing"]),
    ]
    return lines
