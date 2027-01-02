"""The detailed cover letter of one posting, its quality score, and the files that carry it.

Every sentence about the candidate is a fact of the private profile: the sentence the profile gives for letters, or the
CV's own wording. The frames around them say what the posting asks for and what the candidate intends, never what the
candidate did. A Turkish posting gets a Turkish letter only when the private profile holds Turkish sentences
(`letter_tr.json`, keyed by the fingerprint of the English fact); nothing is translated by the engine.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from typing import Any

from ..models import Line
from ..settings import data, profile_dir
from . import compose, strategy, validate
from .requirements import SKILLS, Requirements

LOW, HIGH = 300, 450
TARGET = 90
MAX_FACTS = 8


def key_of(text: str) -> str:
    return hashlib.sha256(compose.squash(text).encode()).hexdigest()[:16]


def turkish_facts() -> dict[str, str]:
    path = profile_dir() / "letter_tr.json"
    if not path.is_file():
        return {}
    got = json.loads(path.read_text(encoding="utf-8")).get("facts", {})
    return {str(k): str(v) for k, v in got.items() if str(v).strip()}


def _words(lines: list[Line]) -> int:
    return sum(len(x.text.split()) for x in lines)


def _similar(a: str, b: str) -> bool:
    x, y = (set(re.findall(r"[a-zçğıöşü]{5,}", t.lower())) for t in (a, b))
    return bool(x and y) and len(x & y) / min(len(x), len(y)) > 0.6


def _facts(
    req: Requirements, family: str, track: strategy.Track, translated: dict[str, str] | None, posting: tuple[str, str]
) -> list[dict[str, Any]]:
    """The facts that answer this posting best, without two that say the same and not all from one employer."""
    pool = [f for f in compose.facts().values() if f["type"] in ("bullet", "impact")]
    if translated is not None:
        pool = [f for f in pool if key_of(f["text"]) in translated]
    ranked = compose._ranked(pool, req, family, track, posting)
    chosen: list[dict[str, Any]] = []
    per: dict[str, int] = {}
    for f in ranked:
        employer = f.get("employer") or ""
        if per.get(employer, 0) >= 2 or any(_similar(f["text"], g["text"]) for g in chosen):
            continue
        per[employer] = per.get(employer, 0) + 1
        chosen.append(f)
        if len(chosen) == MAX_FACTS:
            break
    return chosen


def themes(
    req: Requirements, track: strategy.Track, facts: list[dict[str, Any]]
) -> list[tuple[str, list[dict[str, Any]]]]:
    """The chosen facts under the posting's own requirements, at most three paragraphs of two. The rest stays under ""."""
    left = list(facts)
    out: list[tuple[str, list[dict[str, Any]]]] = []
    # the track's own requirements first, then in the order the posting stresses them
    asked = sorted(req.matched, key=lambda k: -bool(set(SKILLS[k][2]) & set(track.tags[:2])))
    for key in asked:
        if len(out) == 3:
            break
        part = [f for f in left if set(SKILLS[key][2]) & set(f["tags"])][:2]
        if part:
            out.append((key, part))
            left = [f for f in left if f not in part]
    if left:
        out.append(("", left))
    return out


def competencies(req: Requirements, text: str) -> list[str]:
    """Items of the CV's own competency list that the posting asks about."""
    out: list[tuple[int, str]] = []
    patterns = [SKILLS[k][0] for k in req.matched]
    for items in data("career_profile")["competencies"].values():
        for item in items:
            hits = sum(bool(re.search(p, item, re.I)) for p in patterns)
            named = item.split("(")[0].strip().lower()
            if hits or (len(named) > 3 and named in text.lower()):
                out.append((-hits, item))
    return [x for _, x in sorted(out, key=lambda x: x[0])][:8]


def _join(items: list[str], last: str = "and") -> str:
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} {last} {items[-1]}"


def _fill(lines_for: Any, facts: list[dict[str, Any]]) -> list[Line]:
    """As many facts as the letter needs to reach its length, at least four, never past the upper bound."""
    best = lines_for(facts[:4])
    for n in range(5, len(facts) + 1):
        if _words(best) >= LOW + 20:
            break
        more = lines_for(facts[:n])
        if _words(more) > HIGH:
            break
        best = more
    while _words(best) > HIGH and len(facts) > 2:
        facts = facts[:-1]
        best = lines_for(facts[:4])
    return best


# How a paragraph about one requirement opens: by its place in the letter, so two letters do not read alike.
_LEADS_EN = ("You ask for {x}.", "Your description also stresses {x}.", "For {x}, I can point to the following.")
_LEADS_TR = (
    "İlanınız {x} konusunda deneyim arıyor.",
    "{x} de ilanınızda öne çıkıyor.",
    "{x} tarafında şunu paylaşabilirim.",
)
TR_LABEL = {
    "p6": "Primavera P6 ile iş programı",
    "msproject": "MS Project",
    "schedule": "iş programı",
    "evm": "kazanılmış değer analizi",
    "cost": "maliyet kontrolü",
    "value": "değer mühendisliği",
    "forecast": "tahmin ve nakit akışı",
    "change": "değişiklik ve ilave iş yönetimi",
    "claims": "hak talebi yönetimi",
    "contract": "sözleşme incelemesi",
    "commercial": "ticari yönetim",
    "tender": "ihale ve teklif değerlendirmesi",
    "procurement": "satın alma koordinasyonu",
    "subcontract": "taşeron yönetimi",
    "risk": "risk yönetimi",
    "kpi": "performans göstergelerinin takibi",
    "reporting": "yönetim raporlaması",
    "stakeholder": "paydaş yönetimi",
    "sap": "SAP ERP",
    "bim": "BIM tabanlı kontrol",
    "procore": "Procore",
    "automation": "otomasyon paketi arayüzleri",
    "quality": "kalite dokümantasyonu",
    "powerbi": "Power BI",
}


def _cap(text: str) -> str:
    return {"i": "İ", "ı": "I"}.get(text[:1], text[:1].upper()) + text[1:]


_COUNTRIES = dict(
    TR="Türkiye", GB="the United Kingdom", IE="Ireland", DE="Germany", NL="the Netherlands", FR="France", ES="Spain",
    PT="Portugal", IT="Italy", BE="Belgium", SE="Sweden", NO="Norway", DK="Denmark", FI="Finland", PL="Poland",
    AT="Austria", CH="Switzerland", GR="Greece", RO="Romania", RS="Serbia", AE="the United Arab Emirates", QA="Qatar",
    SA="Saudi Arabia", OM="Oman", KW="Kuwait", BH="Bahrain", EG="Egypt", IQ="Iraq", AZ="Azerbaijan", KZ="Kazakhstan",
    UZ="Uzbekistan",
)  # fmt: skip

# the kind of work a posting says it is about; named twice or more, so that a passing word does not count
_FIELDS = (
    ("data centres", r"data cent(er|re)"),
    ("rail", r"\brail|\bmetro\b"),
    ("airports", r"airport"),
    ("water", r"wastewater|water (treatment|infrastructure|utilit)"),
    ("energy", r"renewable|power (plant|generation|station)|\benergy\b"),
    ("oil and gas", r"oil (and|&) gas|petrochem"),
    ("nuclear", r"nuclear"),
    ("life sciences", r"pharma|life science"),
    ("residential building", r"residential"),
    ("roads and bridges", r"highway|bridge"),
    ("manufacturing facilities", r"manufacturing|factory"),
    ("healthcare", r"hospital\b|healthcare"),
    ("hotels", r"\bhotels?\b|hospitality"),
    ("ports and marine works", r"marine|harbour|\bports?\b"),
    ("giga-projects", r"giga[- ]?project"),
)


def fields_of(text: str) -> list[str]:
    counted = ((len(re.findall(p, text, re.I)), name) for name, p in _FIELDS)
    return [name for n, name in sorted(counted, key=lambda x: -x[0]) if n > 1][:3]


def place_of(location: str) -> str:
    """The posting's place as a letter can name it, or nothing when the field names none that is known."""
    got = re.sub(r"\([^)]*\)", " ", location)  # "(On-site)", "(Hybrid)"
    got = re.sub(r"(?i)[\s,\u2013-]*\b(on-?site|hybrid|hibrit)\b", " ", got)
    got = " ".join(got.split()).strip(" ,-\u2013")
    if got and len(got) <= 60 and not re.search(r"[;|/\d()]|remote|multiple|various|flexible|uzaktan", got, re.I):
        return got
    # a list, a code or a long address: the countries it names, in the order written
    from .facts import CITIES, PLACES, plain

    text = plain(location)
    hits = sorted((m.start(), code) for code, p in PLACES.items() if code in _COUNTRIES and (m := re.search(p, text)))
    countries = [_COUNTRIES[code] for _, code in hits]
    if not 0 < len(countries) <= 3:
        return ""
    cities = [name for name, p in CITIES.items() if re.search(p, text)]
    if len(countries) == 1 and len(cities) == 1:
        return f"{cities[0]}, {countries[0]}"
    return _join(countries)


def _english(company: str, title: str, family: str, req: Requirements, text: str, place: str) -> list[Line]:
    say = data("writing")["letter"]
    track = strategy.detect(title, text)
    skills = [SKILLS[k][1] for k in req.matched[:3]]
    ask = f" The posting places particular weight on {_join(skills)}." if skills else ""
    background = say["background"]
    tools = compose.tools_for(req)

    def lines_for(facts: list[dict[str, Any]]) -> list[Line]:
        out = [
            Line("Dear Hiring Team,", ["salutation"]),
            Line(
                say["opening"].format(title=title, company=company, focus=track.name_en, ask=ask),
                [
                    "base-experience",
                    *[f["fact_id"] for f in facts],
                    *compose._supporting(req.matched[:3], compose.facts()),
                ],
            ),
        ]
        for i, (key, part) in enumerate(themes(req, track, facts)):
            said = " ".join(map(compose.sentence, part))
            if key:
                lead = _LEADS_EN[i % len(_LEADS_EN)].format(x=SKILLS[key][1])
            else:
                lead = "Other parts of my record bear on this role as well."
            out.append(Line(f"{lead} {said}", [f["fact_id"] for f in part]))
        use = f" I would draw on {_join(tools)} where your team uses them." if tools else ""
        fields = fields_of(text)
        use += (
            f" Your description places the work in {_join(fields)}, and I would fit the controls to that."
            if fields
            else ""
        )
        out.append(
            Line(
                f"In the {title} role at {company}{f' in {place}' if place else ''} I would aim for {track.offer_en}.{use} I would first learn your "
                "procedures and reporting lines, and suggest changes only where they help the project.",
                ["closing", "tools"],
            )
        )
        out += [
            Line(background, ["education", "tools", "location"]),
            Line(say["close"].format(title=title), ["closing"]),
            Line(say["sign"], ["closing"]),
        ]
        return out

    return _fill(lines_for, _facts(req, family, track, None, (title, text)))


def _turkish(
    company: str, title: str, family: str, req: Requirements, text: str, tr: dict[str, str], place: str
) -> list[Line]:
    mail = data("writing")["mail"]
    track = strategy.detect(title, text)
    skills = [TR_LABEL[k] for k in req.matched[:3]]
    systems = data("career_profile")["systems"][1]
    tools = compose.tools_for(req)

    def lines_for(facts: list[dict[str, Any]]) -> list[Line]:
        opening = f"{company} bünyesindeki {title} pozisyonuna {track.name_tr} alanındaki deneyimimle başvuruyorum. {mail['background_tr']}"
        if skills:
            opening += f" İlanınızda özellikle {_join(skills, 've')} öne çıkıyor."
        out = [Line("Sayın İşe Alım Yetkilisi,", ["salutation"]), Line(opening, ["background"])]
        for i, (key, part) in enumerate(themes(req, track, facts)):
            said = " ".join(tr[key_of(f["text"])] for f in part)
            lead = (
                _cap(_LEADS_TR[i % len(_LEADS_TR)].format(x=TR_LABEL[key]))
                if key
                else "Bu görevi ilgilendiren başka çalışmalarım da var."
            )
            out.append(Line(f"{lead} {said}", [f["fact_id"] for f in part]))
        use = f" Ekibinizin kullandığı yerde {_join(tools, 've')} bilgimden yararlanırım." if tools else ""
        out.append(
            Line(
                f"{title} görevinde{f' ({place})' if place else ''} hedefim {track.offer_tr}.{use} Önce prosedürlerinizi ve raporlama hatlarınızı öğrenir, "
                "değişiklik önerilerimi yalnız projeye yarar sağladığı yerde getiririm.",
                ["closing", "tools"],
            )
        )
        out += [
            Line(f"Kullandığım sistemler: {systems.rstrip('.')}.", ["tools"]),
            Line(
                f"Deneyimimin {company} ekibine nasıl katkı sağlayabileceğini bir görüşmede anlatmaktan memnuniyet duyarım. "
                "Zaman ayırdığınız için teşekkür ederim.",
                ["closing"],
            ),
            Line(f"Saygılarımla,\n{mail['name']}", ["closing"]),
        ]
        return out

    return _fill(lines_for, _facts(req, family, track, tr, (title, text)))


def compose_letter(
    company: str, title: str, family: str, req: Requirements, text: str, location: str = ""
) -> tuple[list[Line], str]:
    """The lines and their language. `title` is the posting's own, already without place and reference notes."""
    if compose.is_turkish(f"{title}\n{text}"):
        tr = turkish_facts()
        if sum(key_of(f["text"]) in tr for f in compose.facts().values()) >= 4:
            return _turkish(company, title, family, req, text, tr, place_of(location)), "tr"
    return _english(company, title, family, req, text, place_of(location)), "en"


def plain(lines: list[Line]) -> str:
    """For a text box of a form: paragraphs, no markup."""
    return "\n\n".join(x.text.strip() for x in lines)


def short(lines: list[Line]) -> str:
    """Greeting, why, the best two facts, close."""
    return plain([*lines[:3], *lines[-2:]])


MECHANICAL = (
    "the role as you describe it turns on",
    "this is the part of my record that answers it most directly",
    "further experience supports the same work",
    "on the technical side, my systems are as follows",
)
# the weights of the letter's score; they add up to 100
WEIGHTS = {"posting": 25, "evidence": 25, "language": 20, "target": 15, "structure": 10, "length": 5}


def quality(letter: str, company: str, title: str, req: Requirements, language: str, posting: str) -> dict[str, Any]:
    """AKY's own measure of a letter against its posting, out of 100. It is not an employer's or an ATS's score, and no
    measure of how well it reads to a person."""
    low = letter.lower()
    turkish = compose.is_turkish(posting)
    top = req.matched[:6]
    wanted = [*req.matched, *req.gaps]
    said = [k for k in wanted if re.search(SKILLS[k][0], letter, re.I) or SKILLS[k][1].lower() in low]
    said += [k for k in wanted if k not in said and TR_LABEL.get(k, "\0").lower() in low]
    bank = [f for f in compose.facts().values() if f["type"] in ("bullet", "impact")]
    tr = turkish_facts() if language == "tr" else {}
    used = [
        s for f in bank if (s := tr.get(key_of(f["text"]), "\0") if language == "tr" else compose.sentence(f)) in letter
    ]
    paragraphs = [x.strip() for x in letter.split("\n\n") if x.strip()]
    sentences = [x.strip() for x in re.split(r"(?<=[.!?])\s+", letter) if x.strip()]
    openers = Counter(x.split()[0] for x in sentences)
    long = sum(len(x.split()) > 40 for x in sentences)
    mechanical = sum(x in low for x in MECHANICAL)
    alike = sum(max(0, n - 4) for n in openers.values())
    words = len(letter.split())
    wrong_language = (language == "tr") != turkish
    parts = {
        # the posting's requirements the letter answers; what the record cannot show counts against it
        "posting": round(25 * sum(k in said for k in top) / len(top) * (1 - 0.4 * len(req.gaps) / len(wanted)))
        if top
        else 10,
        # verified experience, and how much of it is concrete (a number or a named tool)
        "evidence": 3 * min(len(used), 5) + 2 * min(sum(bool(re.search(r"\d|P6|SAP|BIM", x)) for x in used), 5),
        "language": 0 if wrong_language else max(0, 20 - 5 * mechanical - 2 * long - 2 * alike),
        "target": 5 * (company.lower() in low) + 5 * (title.lower() in low) + 5 * (low.count(company.lower()) > 1),
        "structure": 2 * min(5, len(paragraphs) - 1),
        "length": 5 if LOW <= words <= HIGH else 0,
    }
    score = sum(parts.values())
    # a gate: none of these is made up for by the rest
    if wrong_language or mechanical or len(used) < 3:
        score = min(score, 60)
    reasons = []
    if req.gaps:
        reasons.append("Profilde kanıtı olmayan beklentiler: " + ", ".join(SKILLS[k][1] for k in req.gaps))
    if len(used) < 5:
        reasons.append(f"Metinde yalnız {len(used)} doğrulanmış deneyim cümlesi var")
    if not LOW <= words <= HIGH:
        reasons.append(f"Uzunluk {words} kelime (hedef {LOW}-{HIGH})")
    if wrong_language and turkish:
        reasons.append("İlan Türkçe; Türkçe deneyim cümleleri profilde yok, metin İngilizce")
    if not top:
        reasons.append("İlan metninde tanınan beklenti az")
    if alike:
        reasons.append("Cümle başlangıçları tekrar ediyor")
    return {"score": score, "parts": parts, "words": words, "reasons": reasons}


def checked(lines: list[Line], company: str, title: str) -> list[str]:
    """The same gate as the CV's: no number, employer or claim that the named facts do not carry."""
    errors: list[str] = []
    for x in lines:
        found = [validate.line_errors(x, c) for c in (f"{title} role at {company}", title, company)]
        errors += sorted(found, key=len)[0]
    return sorted(set(errors))
