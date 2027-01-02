"""Which kind of work a posting is, and what that changes in its documents.

The track comes from the title first and the duties second. It decides what stands out: which facts lead, which
competencies come first, how the letter opens and what it offers. It adds no claim about the candidate: every statement
of the record still comes from the private profile, and the frames here only name what the posting asks for and what the
candidate intends to do.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Track:
    key: str
    name_en: str
    name_tr: str
    title: str  # pattern in the title; five points a hit
    body: str  # pattern in the duties; one point a hit
    tags: tuple[str, ...]  # fact tags that carry this work, most telling first
    offer_en: str
    offer_tr: str


TRACKS: tuple[Track, ...] = (
    Track(
        "PLANNING",
        "planning and scheduling",
        "planlama ve iş programı",
        r"plann|schedul|planlama|i[şs] program",
        r"programme|schedul|critical path|look-?ahead|baseline|i[şs] program",
        ("schedule", "p6", "controls", "design"),
        "a programme the site, design and procurement teams can work from: a clear baseline, a short look-ahead and an "
        "early word when a sequence is at risk",
        "sahanın, tasarımın ve satın almanın birlikte çalışabileceği bir iş programı kurmak: net bir temel program, kısa "
        "vadeli bir bakış ve risk altındaki sıralamayı erken haber vermek",
    ),
    Track(
        "CONTROLS",
        "project controls",
        "proje kontrol",
        r"project controls?|proje kontrol|\bpmo\b|reporting|raporlama",
        r"earned value|\bevm\b|\bkpis?\b|dashboard|progress report|performance",
        ("controls", "evm", "kpi", "reporting", "forecast"),
        "one consistent picture of time, cost and open items, so that a trend is visible while it can still be corrected",
        "süre, maliyet ve açık konuların tek ve tutarlı bir resmini kurmak; böylece sapma henüz düzeltilebilirken görünsün",
    ),
    Track(
        "COST",
        "cost management",
        "maliyet yönetimi",
        r"\bcost\b|maliyet|b[üu]t[çc]e|budget|quantity survey|value engineer|estimat",
        r"budget|cash ?flow|forecast|payment|valuation|cost control|hakedi[şs]",
        ("cost", "budget", "cashflow", "payment", "value", "sap", "forecast"),
        "tight cost records: budget against actual, checked payment certificates and a forecast that states what it rests on",
        "sıkı maliyet kayıtları tutmak: bütçe-gerçekleşen karşılaştırması, kontrol edilmiş hakedişler ve dayanağı belli "
        "bir tahmin",
    ),
    Track(
        "COMMERCIAL",
        "contracts and commercial management",
        "sözleşme ve ticari yönetim",
        r"commercial|contracts?\b|claims?\b|ticari|s[öo]zle[şs]me|dispute",
        r"variation|claim|dispute|contract (administration|management)|subcontract|s[öo]zle[şs]me",
        ("claims", "contract", "commercial", "change", "subcontract"),
        "documented changes and claims: notices, cost effect and evidence kept together so that settlements rest on facts",
        "belgeli değişiklik ve talep yönetimi: bildirim, maliyet etkisi ve kanıtı bir arada tutarak mutabakatı somut "
        "verilere dayandırmak",
    ),
    Track(
        "TENDER",
        "tender and procurement",
        "ihale ve satın alma",
        r"tender|\bbid\b|proposal|ihale|teklif|procurement|sat[ıi]n ?alma|tedarik",
        r"quotation|\brf[pq]\b|tender|bid level|vendor|supplier",
        ("tender", "procurement", "risk", "commercial", "cashflow"),
        "offers compared on the same scope, with pricing assumptions and risks written down before a decision is taken",
        "teklifleri aynı kapsam üzerinden karşılaştırmak, fiyat varsayımlarını ve riskleri karar verilmeden önce yazıya "
        "dökmek",
    ),
    Track(
        "INDUSTRIAL",
        "industrial and automation projects",
        "endüstriyel ve otomasyon projeleri",
        r"as/?rs|automat|intralogist|warehouse|otomasyon|industrial|end[üu]stri|data cent(er|re)|veri merkezi",
        r"as/?rs|conveyor|automation|intralogist|racking|commissioning|industrial",
        ("automation", "controls", "change", "cost", "procurement"),
        "steady coordination between the steel, automation and construction packages, with interfaces and open items "
        "followed until they are closed",
        "çelik, otomasyon ve inşaat paketleri arasında düzenli koordinasyon sağlamak; arayüzleri ve açık konuları "
        "kapanana kadar takip etmek",
    ),
    Track(
        "CONSTRUCTION",
        "construction delivery",
        "inşaat uygulama",
        r"construction|site manag|[şs]antiye|saha|delivery|structural|in[şs]aat",
        r"site teams|method statement|inspection|\bitp\b|handover|snag",
        ("quality", "schedule", "stakeholder", "cost", "design"),
        "delivery knowledge joined to controls: knowing how a change on site turns into time and cost",
        "uygulama bilgisini proje kontrolüyle birleştirmek: sahadaki bir değişikliğin süreye ve maliyete nasıl "
        "yansıdığını bilmek",
    ),
    Track(
        "PROJECT_MANAGEMENT",
        "project and engineering management",
        "proje ve mühendislik yönetimi",
        r"project (manag|lead|director|engineer)|programme manag|program manag|engineering manag|proje (y[öo]net|m[üu]d[üu]r|m[üu]hendis)",
        r"stakeholder|coordinat|leadership|multidisciplin",
        ("stakeholder", "controls", "risk", "commercial", "schedule"),
        "clear coordination between disciplines and parties, with decisions, owners and dates written down",
        "disiplinler ve taraflar arasında net koordinasyon kurmak; kararları, sorumluları ve tarihleri yazılı hale "
        "getirmek",
    ),
    Track(
        "CONSULTANCY",
        "technical advisory",
        "teknik danışmanlık",
        r"consult|advis|dan[ıi][şs]man|m[üu][şs]avir|supervision|kontroll[üu]k",
        r"client advice|advisory|due diligence|consultan",
        ("reporting", "risk", "contract", "quality", "stakeholder"),
        "advice a client can act on: checked documents, stated assumptions and a short, plain recommendation",
        "işverenin uygulayabileceği bir danışmanlık sunmak: kontrol edilmiş belgeler, açık varsayımlar ve kısa, net bir "
        "öneri",
    ),
)
BY_KEY = {t.key: t for t in TRACKS}


def detect(title: str, text: str) -> Track:
    """The first track wins a tie, and project controls is the answer when nothing is recognised."""
    scores = {
        t.key: 5 * len(re.findall(t.title, title, re.I)) + min(4, len(re.findall(t.body, text, re.I))) for t in TRACKS
    }
    best = max(TRACKS, key=lambda t: scores[t.key])
    return best if scores[best.key] else BY_KEY["CONTROLS"]
