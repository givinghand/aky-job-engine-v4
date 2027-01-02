"""What the panel filters a posting by, read from its title, location and text. Nothing here scores or rejects.

Every value is a code; the panel names it in Turkish. What cannot be read stays empty ("unknown"), never guessed.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

from ..database import Conn
from . import enrich

VERSION = "facts-4"


def plain(text: str) -> str:
    """Lower case without the Turkish marks, so one pattern reads both spellings."""
    return text.translate(str.maketrans("İIŞĞÜÖÇışğüöçâ", "iisguocisguoca")).lower()


# The order breaks a tie. The title weighs five times the text.
AREAS: dict[str, str] = {
    "PROJECT_CONTROLS": r"project controls?|proje kontrol|\bpmo\b|earned value|\bevm\b|progress report|performance report",
    "PLANNING": r"\bplann?(er|ing)\b|schedul|planlama|is program|primavera",
    "COST": r"\bcost|maliyet|butce|budget|quantity survey|\bqs\b|estimat|value engineer|hakedis|deger muhendis",
    "CONTRACTS_COMMERCIAL": r"commercial (manag|lead|director|engineer|officer|specialist)|contracts? (manag|engineer|admin|special|lead|director)|"
    r"\bclaims?\b|ticari|sozlesme|dispute|variation",
    "TENDER": r"\btender|\bbid\b|proposal|ihale|teklif|pre-?construction",
    "TECHNICAL_OFFICE": r"technical office|teknik ofis",
    "ENGINEERING_MANAGEMENT": r"engineering manag|design manag|muhendislik (yonetici|mudur)|tasarim (yonetici|mudur|koordina)|technical (manager|director)|teknik mudur",
    "CONSTRUCTION_MANAGEMENT": r"construction manag|site manag|santiye (sef|mudur)|insaat mudur|saha (sef|mudur)",
    "PROCUREMENT": r"procurement|purchas|satin ?alma|tedarik|subcontracts? (manag|admin|lead)|taseron yonet|\bbuyer\b|"
    r"approvvigionament|acheteur",
    "SUPERVISION": r"supervision|kontrolluk|clerk of works|resident engineer",
    "CONSULTANCY": r"consult|advis|danisman|musavir|owner'?s engineer",
    "ASRS_AUTOMATION": r"as/?rs|warehouse automation|intralogist|intralojisti|material handling|otomatik depo|depo otomasyon|industrial automation|endustriyel otomasyon|conveyor",
    "PROJECT_MANAGEMENT": r"project (manag|lead|director|coordinat)|program(me)? (manag|director)|proje (yonet|mudur|koordina)",
}
INDUSTRIES: dict[str, str] = {
    "ASRS_INTRALOGISTICS": r"as/?rs|warehouse automation|intralogist|intralojisti|material handling|otomatik depo|depo otomasyon",
    "DATA_CENTRE": r"data cent(er|re)|veri merkezi",
    "RAIL_METRO": r"\brail(way)?\b|\bmetro\b|demiryolu|rayli sistem",
    "ENERGY": r"\benergy\b|enerji|power plant|santral|renewable|yenilenebilir|substation|\bsolar\b|\bwind farm",
    "INFRASTRUCTURE": r"(?<!\bai )(?<!\bit )(?<!cloud )(?<!data )(?<!digital )(?<!technology )infrastructure|altyapi|highway|otoyol|\bbridge|kopru|tunnel|tunel|airport|havalimani|\bport\b",
    "LOGISTICS_WAREHOUSE": r"logistics|lojistik|warehouse|\bdepo\b",
    "INDUSTRIAL": r"industrial (plant|facilit|project)|endustriyel (tesis|proje)|fabrika|manufacturing|factory|petrochemical|process plant",
    "EPC": r"\bepcm?\b",
    "BUILDINGS": r"\bbuildings\b|\bbuilding (projects?|construction|works|services)|ustyapi|residential|konut|high-?rise|hotel|\botel\b|hospital|hastane|mixed[- ]use|fit-?out",
    "CONSULTANCY": r"consultancy|consulting|danismanlik|musavirlik",
}
# country code: names and cities found in posting locations
PLACES: dict[str, str] = {
    "TR": r"turkiye|turkey|istanbul|ankara|izmir|kocaeli|gebze|bursa|antalya|adana|mersin|eskisehir|konya|kayseri|gaziantep|tekirdag|corlu|sakarya|manisa|"
    r"mugla|bodrum|canakkale|balikesir|denizli|samsun|trabzon|hatay|iskenderun|akkuyu|kadikoy|atasehir|umraniye|maslak|levent|sisli|maltepe|kartal|pendik|tuzla",
    "GB": r"united kingdom|\buk\b|england|scotland|wales|london|manchester|birmingham|glasgow|edinburgh|leeds|bristol",
    "IE": r"ireland|dublin|\bcork\b",
    "DE": r"germany|deutschland|berlin|munich|munchen|frankfurt|hamburg|cologne|dusseldorf|stuttgart",
    "NL": r"netherlands|amsterdam|rotterdam|eindhoven|utrecht|the hague",
    "FR": r"france|\bparis\b|lyon|marseille",
    "ES": r"\bspain|madrid|barcelona|\bzaragoza",
    "PT": r"portugal|lisbon|lisboa|porto\b|sines",
    "IT": r"\bitaly|italia|milan\b|milano|\brome\b|roma\b",
    "BE": r"belgium|brussels|antwerp",
    "SE": r"sweden|stockholm|gothenburg",
    "NO": r"norway|oslo",
    "DK": r"denmark|copenhagen",
    "FI": r"finland|helsinki",
    "PL": r"poland|warsaw|krakow|wroclaw|gdansk",
    "AT": r"austria|vienna",
    "CH": r"switzerland|zurich|geneva",
    "GR": r"greece|athens",
    "RO": r"romania|bucharest",
    "RS": r"serbia|belgrade",
    "AE": r"\buae\b|emirates|dubai|abu dhabi",
    "QA": r"qatar|doha",
    "SA": r"saudi|riyadh|jeddah|dammam|neom|\bksa\b",
    "OM": r"\boman\b|muscat",
    "KW": r"kuwait",
    "BH": r"bahrain|manama",
    "EG": r"egypt|cairo",
    "IQ": r"\biraq|baghdad|erbil|basra",
    "AZ": r"azerbaijan|baku",
    "KZ": r"kazakhstan|astana|almaty",
    "UZ": r"uzbekistan|tashkent",
    "RU": r"russia|moscow",
    "IN": r"\bindia\b|mumbai|bangalore|bengaluru|hyderabad|delhi|pune|chennai",
    "SG": r"singapore",
    "MY": r"malaysia|kuala lumpur",
    "JP": r"japan|tokyo",
    "PH": r"philippines|manila",
    "AU": r"australia|sydney|melbourne|brisbane|\bperth\b|adelaide",
    "NZ": r"new zealand|auckland",
    "CA": r"canada|toronto|vancouver|montreal|calgary|ontario|quebec|alberta|british columbia|ottawa|edmonton",
    "US": r"united states|\bu\.?s\.?a?\b|new york|san francisco|texas|chicago|denver|houston|los angeles|seattle|california|virginia|ohio|atlanta|dallas|austin|phoenix|boston|"
    r"alabama|arizona|arkansas|colorado|connecticut|delaware|florida|illinois|indiana|\biowa\b|kansas|kentucky|louisiana|maryland|massachusetts|michigan|minnesota|"
    r"mississippi|missouri|montana|nebraska|nevada|new hampshire|new jersey|new mexico|north carolina|north dakota|oklahoma|oregon|pennsylvania|rhode island|south carolina|"
    r"south dakota|tennessee|\butah\b|vermont|washington|wisconsin|wyoming|abilene|\breno\b|portland|san jose|san diego|sacramento|las vegas|salt lake|charlotte|columbus|"
    r"nashville|memphis|detroit|miami|orlando|tampa|pittsburgh|philadelphia|minneapolis",
    "ZA": r"south africa|johannesburg|cape town",
    "NG": r"nigeria|lagos",
    "SN": r"senegal|dakar",
    "LY": r"libya|tripoli",
    "DZ": r"algeria|algiers",
}
CITIES: dict[str, str] = {
    "İstanbul": r"istanbul|kadikoy|atasehir|umraniye|maslak|levent|sisli|maltepe|kartal|pendik|tuzla|kagithane|besiktas|sariyer",
    "Ankara": r"ankara",
    "İzmir": r"izmir",
    "Kocaeli": r"kocaeli|gebze|izmit",
    "Bursa": r"bursa",
    "Antalya": r"antalya",
    "Adana": r"adana",
    "Mersin": r"mersin|akkuyu",
    "Eskişehir": r"eskisehir",
    "Gaziantep": r"gaziantep",
    "Konya": r"konya",
    "Tekirdağ": r"tekirdag|corlu",
    "Sakarya": r"sakarya",
    "Manisa": r"manisa",
    "Muğla": r"mugla|bodrum",
    "Hatay": r"hatay|iskenderun",
    "London": r"london",
    "Glasgow": r"glasgow",
    "Edinburgh": r"edinburgh",
    "Birmingham": r"birmingham",
    "Bristol": r"bristol",
    "Leeds": r"leeds",
    "Liverpool": r"liverpool",
    "Newcastle": r"newcastle",
    "Brighton": r"brighton",
    "Crawley": r"crawley",
    "Abingdon": r"abingdon",
    "Nanterre": r"nanterre",
    "Manchester": r"manchester",
    "Dublin": r"dublin",
    "Berlin": r"berlin",
    "Frankfurt": r"frankfurt",
    "Munich": r"munich|munchen",
    "Amsterdam": r"amsterdam",
    "Madrid": r"madrid",
    "Barcelona": r"barcelona",
    "Lisbon": r"lisbon|lisboa",
    "Paris": r"\bparis\b",
    "Milan": r"milan\b|milano",
    "Warsaw": r"warsaw",
    "Dubai": r"dubai",
    "Abu Dhabi": r"abu dhabi",
    "Doha": r"doha",
    "Riyadh": r"riyadh",
    "Jeddah": r"jeddah",
    "Cairo": r"cairo",
    "Baku": r"baku",
    "New York": r"new york",
    "Houston": r"houston",
    "Toronto": r"toronto",
    "Sydney": r"sydney",
    "Melbourne": r"melbourne",
    "Singapore": r"singapore",
}
US_STATE = re.compile(
    r",\s?(AL|AK|AZ|AR|CA|CO|CT|DC|FL|GA|HI|IA|ID|IL|IN|KS|KY|LA|MA|MD|ME|MI|MN|MO|MS|MT|NC|ND|NE|NH|NJ|NM|NV|NY|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VA|VT|WA|WI|WV|WY)\b"
)
LEVELS = {"SUPERVISOR": "LEAD_CHIEF", "JUNIOR": "ENGINEER"}
# Titles that name a job but no rank.
PROFESSIONAL = r"planner|scheduler|analyst|consultant|co-?ordinator|buyer|paralegal|estimator|surveyor|advis[eo]r|officer|administrator|koordinator|danisman"


INTERN = r"\bintern(ship)?\b|stajyer|stagiaire|praktikant"


def work_area(title: str, text: str) -> tuple[str, list[str]]:
    t, body = plain(title), plain(text)
    scores = {n: 5 * len(re.findall(p, t)) + min(4, len(re.findall(p, body))) for n, p in AREAS.items()}
    named = {n for n, p in AREAS.items() if re.search(p, t)}
    if "PROJECT_MANAGEMENT" in named and "CONSULTANCY" in named:
        scores["CONSULTANCY"] -= 5 * len(re.findall(AREAS["CONSULTANCY"], t))  # "(Consultancy)" says for whom
    best = max(scores, key=lambda n: scores[n])
    if not named and "project engineer" in t:
        # The title names no area: design leadership or delivery, whatever words the text repeats.
        best = "ENGINEERING_MANAGEMENT" if len(re.findall(r"design manag", body)) >= 2 else "PROJECT_MANAGEMENT"
    elif not scores[best] or (not named and scores[best] < 3):
        return "OTHER", []
    return best, sorted((n for n, v in scores.items() if n != best and v >= 3), key=lambda n: -scores[n])[:3]


def industries(company: str, title: str, text: str) -> list[str]:
    head, body = plain(f"{company}\n{title}"), plain(text)
    found = [n for n, p in INDUSTRIES.items() if re.search(p, head) or len(re.findall(p, body)) >= 2]
    return found[:3] or ["OTHER"]


def level(title: str) -> str:
    if re.search(INTERN, plain(title)):
        return "ENGINEER"
    got = enrich.seniority(title)
    if got == "UNKNOWN":
        if re.search(r"superintendent|supervisor|foreman", plain(title)):
            return "LEAD_CHIEF"
        if re.search(PROFESSIONAL, plain(title)):
            return "SPECIALIST"
    return LEVELS.get(got, got)


def place(location: str, title: str = "") -> tuple[str | None, str | None]:
    """Country and city of the first place named. Several countries in one line: the one written first."""
    text = plain(location)
    hits = [(m.start(), code) for code, p in PLACES.items() if (m := re.search(p, text))]
    country = min(hits)[1] if hits else ("US" if US_STATE.search(location) else None)
    cities = [(m.start(), name) for name, p in CITIES.items() if (m := re.search(p, text))]
    city = min(cities)[1] if cities else None
    # "Cost Manager - Norway" listed in the London office: the title says where the work is.
    if m := re.search(r"\s[-\u2013|,]\s*([a-z ]+)$", plain(title)):
        named = next((code for code, p in PLACES.items() if re.fullmatch(f"(?:{p})", m[1].strip())), None)
        if named and country and named != country:
            return named, None
    return country, city


def employment(title: str, workplace: str | None, text: str) -> str | None:
    head, body = plain(f"{title} {workplace or ''}"), plain(text)
    for name, p in (
        ("INTERNSHIP", INTERN),
        ("TEMPORARY", r"temporary|gecici (pozisyon|sureli)|maternity cover"),
        (
            "CONTRACT",
            r"fixed[- ]term|contract (position|role|basis|assignment)|\(contract\)|belirli sureli|proje bazli|\bfreelance\b",
        ),
        ("FULL_TIME", r"full[- ]?time|tam zamanli|permanent (position|role)"),
    ):
        if re.search(p, head) or re.search(p, body):
            return name
        # "Open to discussing part time" is an offer, not the job: the text must say it of the position.
        if name == "INTERNSHIP" and (
            re.search(r"part[- ]?time|yari zamanli", head)
            or re.search(r"part[- ]?time (position|role|job|contract|basis)|employment type:? part|yari zamanli", body)
        ):
            return "PART_TIME"
    return None


UNITS = {"minute": 0.0007, "dakika": 0.0007, "hour": 1 / 24, "saat": 1 / 24, "day": 1.0, "gun": 1.0, "week": 7.0, "hafta": 7.0,
         "month": 30.4, "ay": 30.4, "year": 365.0, "yil": 365.0}  # fmt: skip


# Said about the job itself, not a word that happens to occur ("hybrid cloud", "remote sites").
TEXT_MODELS = (
    (
        "HYBRID",
        r"hybrid (work|working|role|position|model|arrangement|schedule|setup)|(work|working) (in a )?hybrid|hibrit (calisma|model)|"
        r"(work (model|pattern|arrangement)|location)\s*:\s*-?\s*hybrid",
    ),
    (
        "REMOTE",
        r"(fully|100%) remote|remote[- ](position|role|working arrangement)|(position|role) is remote|uzaktan calisma|"
        r"(work (model|pattern|arrangement)|location)\s*:\s*-?\s*remote",
    ),
    (
        "ONSITE",
        r"telework type\s*:\s*full-?time office|(work (model|pattern|arrangement)|location)\s*:\s*-?\s*on-?site|"
        r"(position|role) is (fully )?(on-?site|based full-?time in)",
    ),
)


def work_model(workplace: str | None, location: str, title: str, text: str) -> str | None:
    """The source's own field or the title and place line first; the text only where they say nothing."""
    said = enrich.work_model(workplace, location, title)
    if said:
        return said
    body = plain(text)
    return next((name for name, p in TEXT_MODELS if re.search(p, body)), None)


def published(raw: str, observed: datetime) -> tuple[datetime | None, str]:
    """A posting's own wording of its age. A date is exact to the day, "4 months ago" only roughly; else unknown."""
    text = plain(raw).strip()
    if m := re.search(r"\b(20\d\d)-(\d\d)-(\d\d)(?!\d)", text):
        parts = (int(m[1]), int(m[2]), int(m[3]))
    elif m := re.search(r"\b(\d{1,2})[./](\d{1,2})[./](20\d\d)\b", text):
        parts = (int(m[3]), int(m[2]), int(m[1]))
    else:
        parts = None
    if parts:
        try:
            return datetime(*parts, tzinfo=UTC), "DAY"
        except ValueError:
            return None, "UNKNOWN"
    if re.search(r"\b(today|just now|bugun|az once)\b", text):
        return observed, "DAY"
    if re.search(r"\b(yesterday|dun)\b", text):
        return observed - timedelta(days=1), "DAY"
    m = re.search(
        r"\b(\d{1,3}|a|an|one|bir)\+?\s*(minute|hour|day|week|month|year|dakika|saat|gun|hafta|ay|yil)s?\b[\s.]*(ago|once)",
        text,
    )
    if not m:
        return None, "UNKNOWN"
    n = int(m[1]) if m[1].isdigit() else 1
    return observed - timedelta(days=n * UNITS[m[2]]), "APPROXIMATE"


def run(conn: Conn) -> dict[str, int]:
    """Fills the facts of every posting that has none or has older ones, the filtered and closed ones too."""
    rows = conn.execute(
        """select j.id, j.title, j.description, j.location, j.workplace_type, c.legal_name as company from job_postings j
           join companies c on c.id = j.company_id
           where j.facts_version is distinct from %s || ':' || j.description_hash""",
        (VERSION,),
    ).fetchall()
    values = []
    for r in rows:
        title, text, where = r["title"], r["description"] or "", r["location"] or ""
        area, tags = work_area(title, text)
        country, city = place(where, title)
        values.append(
            (area, tags, industries(r["company"], title, text), level(title), country, city,
             employment(title, r["workplace_type"], text), enrich.side(where),
             work_model(r["workplace_type"], where, title, text), VERSION, r["id"])
        )  # fmt: skip
    with conn.cursor() as cur:
        cur.executemany(
            """update job_postings set work_area = %s, work_area_tags = %s, industry = %s, level = %s, country_code = %s,
               city = %s, employment_type = %s, city_side = %s, work_model = %s,
               facts_version = %s || ':' || description_hash where id = %s""",
            values,
        )
    # Publication dates that an import handed in as words.
    dated = 0
    for r in conn.execute(
        """select j.id, i.details->>'published_raw' as raw, i.observed_at from job_postings j
           join lateral (select * from intake_inbox x where x.job_id = j.id and x.details ? 'published_raw' order by x.id limit 1) i on true
           where j.published_raw is null"""
    ).fetchall():
        at, precision = published(r["raw"], r["observed_at"])
        conn.execute(
            """update job_postings set published_raw = %s, published_observed_at = %s,
               published_at = coalesce(published_at, %s),
               published_precision = case when published_at is null then %s else published_precision end where id = %s""",
            (r["raw"], r["observed_at"], at, precision, r["id"]),
        )
        dated += 1
    conn.commit()
    return {"described": len(values), "dated": dated}
