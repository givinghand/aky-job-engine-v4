"""Which approved answer a form question asks for. No match, or more than one, means that the owner is asked.

The operator learns only the names of the approved answers and whether each one exists. It never invents an answer,
and it never answers a question about health, origin, convictions or consent, whatever the bank says.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# Answer name in the profile's approved_answer_bank.json -> questions that ask exactly for it.
QUESTIONS: dict[str, str] = {
    "current_location": r"current (location|city)|where are you (currently )?(based|located)|city of residence|bulunduğunuz (şehir|il)|ikamet ettiğiniz (şehir|il)",
    "work_mode_preference": r"(preferred|preference for) (work(ing)? (mode|model|arrangement))|work(ing)? (mode|model) preference|çalışma (şekli|modeli) tercih",
    "languages": r"(which|what) languages do you speak|language skills|languages spoken|bildiğiniz (yabancı )?diller",
    "work_authorization_outside_turkiye": r"(legally )?(authori[sz]ed|right|eligible|permitted) to work|work (permit|authori[sz]ation)|çalışma izni",
    "visa_sponsorship_needed": r"\bsponsor(ship)?\b|vize (desteği|sponsorluğu)",
    "salary_expectation": r"salary|compensation expectation|expected (pay|compensation|remuneration)|(maaş|ücret) beklenti",
    "relocation": r"relocat|taşınma|şehir değişikliği",
    "notice_period": r"notice period|earliest start|when can you start|available to start|ihbar süre|ne zaman başla",
}
_RULES = {key: re.compile(rx, re.IGNORECASE) for key, rx in QUESTIONS.items()}
OWNER_ONLY = re.compile(
    r"disab|engelli|health|sağlık|race|ethnic|etnik|gender|cinsiyet|\bsex|veteran|religio|\bdini?\b|criminal|convict|sabıka|"
    r"consent|agree|\baccept|onaylıyorum|kabul ediyorum|açık rıza|kvkk|gdpr|military|askerlik|marital|medeni|age\b|date of birth|doğum",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Question:
    label: str
    required: bool = True


@dataclass(frozen=True)
class Plan:
    fill: dict[str, str]  # question -> answer name
    ask: tuple[dict[str, str | None], ...]  # what the owner has to answer first

    @property
    def complete(self) -> bool:
        return not self.ask


def match(label: str) -> str | None:
    if OWNER_ONLY.search(label):
        return None
    hits = [key for key, rx in _RULES.items() if rx.search(label)]
    return hits[0] if len(hits) == 1 else None


def plan(questions: tuple[Question, ...], states: dict[str, str]) -> Plan:
    """An optional question without an approved answer stays empty. A required one stops the form."""
    fill: dict[str, str] = {}
    ask: list[dict[str, str | None]] = []
    for q in questions:
        key = match(q.label)
        if key and states.get(key) == "APPROVED":
            fill[q.label] = key
        elif q.required:
            ask.append({"question": " ".join(q.label.split())[:300], "key": key})
    return Plan(fill, tuple(ask[:20]))
