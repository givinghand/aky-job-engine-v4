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
from typing import Any

from ..models import Line
from ..settings import data, profile_dir
from . import compose, validate
from .requirements import SKILLS, Requirements

LOW, HIGH = 300, 450
TARGET = 90
MAX_FACTS = 8
# The CV's bullets start with a past tense verb; those read as a first person sentence with "I" in front.
_VERB = re.compile(r"^(?:[A-Z][a-z]+ed|Led|Built|Ran|Kept|Wrote|Oversaw|Drove|Set)\b")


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


def _lower(text: str) -> str:
    return text[:1].lower() + text[1:]


def sentence(fact: dict[str, Any]) -> str:
    """One fact as a sentence of a letter, in English."""
    if fact.get("letter"):
        return str(fact["letter"])
    text, employer = str(fact["text"]).strip(), fact.get("employer")
    at = employer if employer and employer not in text else None
    if _VERB.match(text):
        return f"At {at} I {_lower(text)}" if at else f"I {_lower(text)}"
    head = str(fact.get("heading") or "").strip()
    lead = " at ".join(x for x in (head, at) if x)
    return f"{lead}: {text}" if lead else text


def _similar(a: str, b: str) -> bool:
    x, y = (set(re.findall(r"[a-zçğıöşü]{5,}", t.lower())) for t in (a, b))
    return bool(x and y) and len(x & y) / min(len(x), len(y)) > 0.6


def _facts(req: Requirements, family: str, translated: dict[str, str] | None) -> list[dict[str, Any]]:
    """The facts that answer this posting best, without two that say the same and not all from one employer."""
    pool = [f for f in compose.facts().values() if f["type"] in ("bullet", "impact")]
    if translated is not None:
        pool = [f for f in pool if key_of(f["text"]) in translated]
    ranked = compose._ranked(pool, req, family)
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


def _english(company: str, title: str, family: str, req: Requirements, text: str) -> list[Line]:
    say = data("writing")["letter"]
    focus, evidence = data("writing")["family_focus"][family]
    skills = [SKILLS[k][1] for k in req.matched[:5]]
    items = competencies(req, text)
    systems = data("career_profile")["systems"][1]
    ask = say["ask"].format(skills=_join(skills[:3])) if skills else ""

    def lines_for(facts: list[dict[str, Any]]) -> list[Line]:
        out = [
            Line("Dear Hiring Team,", ["salutation"]),
            Line(
                say["opening"].format(title=title, company=company, focus=focus, ask=ask),
                ["base-experience", *evidence, *compose._supporting(req.matched[:3], compose.facts())],
            ),
        ]
        first, rest = facts[:2], facts[2:]
        if first:
            lead = (
                f"The role as you describe it turns on {_join(skills[:4])}. This is the part of my record that answers it most directly."
                if skills
                else "These are the parts of my record that are closest to the duties you describe."
            )
            out.append(Line(" ".join([lead, *map(sentence, first)]), [f["fact_id"] for f in first]))
        for i in range(0, len(rest), 3):
            part = rest[i : i + 3]
            lead = (
                "Further experience supports the same work." if i == 0 else "I can add to this from other assignments."
            )
            out.append(Line(" ".join([lead, *map(sentence, part)]), [f["fact_id"] for f in part]))
        tools = f"On the technical side, my systems are as follows: {systems.rstrip('.')}."
        if items:
            tools = f"The areas of my CV closest to your requirements are {_join(items)}. {tools}"
        out.append(Line(tools, ["competencies", "tools"]))
        aim = _join(skills[:3]) if skills else focus
        out.append(
            Line(
                f"What I would aim to bring to the {title} role at {company} in its first months is careful work on {aim}: "
                "understanding how your team measures progress and cost today, making the open points visible early, and giving "
                "the people who decide a clear basis to act on. I would adapt to your procedures and reporting lines first and "
                "propose changes only where they help the project.",
                ["closing"],
            )
        )
        out += [
            Line(say["background"], ["education", "tools", "location"]),
            Line(say["close"].format(title=title), ["closing"]),
            Line(say["sign"], ["closing"]),
        ]
        return out

    return _fill(lines_for, _facts(req, family, None))


def _turkish(company: str, title: str, family: str, req: Requirements, text: str, tr: dict[str, str]) -> list[Line]:
    mail = data("writing")["mail"]
    skills = [SKILLS[k][1] for k in req.matched[:5]]
    items = competencies(req, text)
    systems = data("career_profile")["systems"][1]

    def lines_for(facts: list[dict[str, Any]]) -> list[Line]:
        opening = f"{company} bünyesindeki {title} pozisyonu için başvurmak istiyorum. {mail['background_tr']}"
        if skills:
            opening += f" İlanınızda öne çıkan {_join(skills[:3], 've')} konuları, deneyimimin merkezinde olan ve geliştirmek istediğim alanlardır."
        out = [Line("Sayın İşe Alım Yetkilisi,", ["salutation"]), Line(opening, ["background"])]
        say = lambda part: " ".join(tr[key_of(f["text"])] for f in part)  # noqa: E731
        first, rest = facts[:2], facts[2:]
        if first:
            out.append(
                Line(
                    f"Tarif ettiğiniz göreve en doğrudan karşılık gelen çalışmalarım şunlardır. {say(first)}",
                    [f["fact_id"] for f in first],
                )
            )
        for i in range(0, len(rest), 3):
            part = rest[i : i + 3]
            lead = (
                "Aynı işi destekleyen diğer deneyimlerim de var."
                if i == 0
                else "Bunlara başka görevlerimden de ekleyebilirim."
            )
            out.append(Line(f"{lead} {say(part)}", [f["fact_id"] for f in part]))
        tools = f"Teknik tarafta kullandığım sistemler: {systems.rstrip('.')}."
        if items:
            tools = f"Özgeçmişimde aradığınız niteliklere en yakın başlıklar: {', '.join(items)}. {tools}"
        out.append(Line(tools, ["competencies", "tools"]))
        aim = _join(skills[:3], "ve") if skills else "projenin planlama, maliyet ve koordinasyon işleri"
        out.append(
            Line(
                f"{title} görevinde ilk aylardaki hedefim {aim} konularında düzenli ve izlenebilir bir çalışma ortaya koymak olur. "
                "Önce ekibinizin ilerlemeyi ve maliyeti bugün nasıl takip ettiğini, prosedürlerinizi ve raporlama hatlarınızı "
                "öğrenmek; açık kalan konuları erken görünür kılmak ve karar vericilere net bir dayanak sunmak isterim. "
                "Değişiklik önerilerimi yalnız projeye somut yarar sağladığı yerde getiririm.",
                ["closing"],
            )
        )
        out += [
            Line(
                f"Deneyimimin {company} ekibine nasıl katkı sağlayabileceğini bir görüşmede anlatmaktan memnuniyet duyarım. "
                "Özgeçmişimi incelemeniz için paylaşabilirim. Zaman ayırdığınız için teşekkür ederim.",
                ["closing"],
            ),
            Line(f"Saygılarımla,\n{mail['name']}", ["closing"]),
        ]
        return out

    return _fill(lines_for, _facts(req, family, tr))


def compose_letter(company: str, title: str, family: str, req: Requirements, text: str) -> tuple[list[Line], str]:
    """The lines and their language. `title` is the posting's own, already without place and reference notes."""
    if compose.is_turkish(f"{title}\n{text}"):
        tr = turkish_facts()
        if sum(key_of(f["text"]) in tr for f in compose.facts().values()) >= 4:
            return _turkish(company, title, family, req, text, tr), "tr"
    return _english(company, title, family, req, text), "en"


def plain(lines: list[Line]) -> str:
    """For a text box of a form: paragraphs, no markup."""
    return "\n\n".join(x.text.strip() for x in lines)


def short(lines: list[Line]) -> str:
    """Greeting, why, the best two facts, close."""
    return plain([*lines[:3], *lines[-2:]])


def quality(letter: str, company: str, title: str, req: Requirements, language: str, posting: str) -> dict[str, Any]:
    """AKY's own measure of a letter against its posting, out of 100. It is not an employer's or an ATS's score."""
    low = letter.lower()
    turkish = compose.is_turkish(posting)
    wanted = [*req.matched, *req.gaps]
    said = [k for k in wanted if re.search(SKILLS[k][0], letter, re.I) or SKILLS[k][1].lower() in low]
    top = req.matched[:6]
    duties = round(25 * sum(k in said for k in top) / len(top)) if top else 15
    bank = compose.facts().values()
    tr = turkish_facts() if language == "tr" else {}
    used = sum(
        (tr.get(key_of(f["text"]), "\0") if language == "tr" else sentence(f)) in letter
        for f in bank
        if f["type"] in ("bullet", "impact")
    )
    evidence = round(25 * min(used, 5) / 5)
    skills = round(20 * sum(k in said for k in wanted) / len(wanted)) if wanted else 12
    terms = round(15 * min(1.0, len(said) / max(1, min(len(wanted), 6)))) if wanted else 9
    words = len(letter.split())
    own = 4 * (company.lower() in low) + 3 * (title.lower() in low) + 3 * (LOW <= words <= HIGH)
    language_points = 5 if (language == "tr") == turkish else 0
    reasons = []
    if req.gaps:
        reasons.append("Profilde kanıtı olmayan beklentiler: " + ", ".join(SKILLS[k][1] for k in req.gaps))
    if used < 5:
        reasons.append(f"Metinde yalnız {used} doğrulanmış deneyim cümlesi var")
    if not LOW <= words <= HIGH:
        reasons.append(f"Uzunluk {words} kelime (hedef {LOW}-{HIGH})")
    if not language_points:
        reasons.append("İlan Türkçe; Türkçe deneyim cümleleri profilde yok, metin İngilizce")
    if not top:
        reasons.append("İlan metninde tanınan beklenti az")
    return {"score": duties + evidence + skills + terms + own + language_points, "words": words, "reasons": reasons}


def checked(lines: list[Line], company: str, title: str) -> list[str]:
    """The same gate as the CV's: no number, employer or claim that the named facts do not carry."""
    errors: list[str] = []
    for x in lines:
        found = [validate.line_errors(x, c) for c in (f"{title} role at {company}", title, company)]
        errors += sorted(found, key=len)[0]
    return sorted(set(errors))
