"""Deterministic filter and score. The title says what a job is; single words in the text never reject it."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

from ..database import Conn, audit, scalar
from ..settings import config, data
from ..state.idempotency import enqueue

VERSION = "rules-16"
AUTHORIZATION = "work_authorization_outside_turkiye"
SALARY = "salary_expectation"
FULL_TEXT = 400  # characters; a shorter posting has a title but no criteria to judge or tailor to

_PREFERRED_CLAUSE = re.compile(
    r"\b(preferred|nice[- ]to[- ]have|a plus|is a plus|advantageous|desirable|bonus|asset|optional|ideal(ly)?|"
    r"tercihen|tercih sebebi|avantaj|art[ıi] de[ğg]er)\b",
    re.I,
)
_MANDATORY_CLAUSE = re.compile(
    r"\b(required|mandatory|essential|must (have|hold|be)|zorunlu|[şs]art(t[ıi]r)?)\b",
    re.I,
)


def _has_hard_match(pattern: re.Pattern[str], text: str) -> bool:
    """True when at least one match appears in a mandatory/neutral clause rather than a preferred/nice-to-have one."""
    for m in pattern.finditer(text):
        lo = max(text.rfind("\n", 0, m.start()), text.rfind(".", 0, m.start())) + 1
        hi_nl, hi_dot = text.find("\n", m.end()), text.find(".", m.end())
        hi_candidates = [x for x in (hi_nl, hi_dot) if x != -1]
        hi = min(hi_candidates) if hi_candidates else len(text)
        clause = text[lo:hi]
        if _PREFERRED_CLAUSE.search(clause) and not _MANDATORY_CLAUSE.search(clause):
            continue
        return True
    return False


@lru_cache
def _rx(patterns: tuple[str, ...]) -> re.Pattern[str]:
    return re.compile("|".join(f"(?:{p})" for p in patterns), re.I)


def _cfg(name: str) -> re.Pattern[str]:
    return _rx(tuple(config("search_profiles")[name]))


def _hits(name: str, text: str) -> int:
    return len({m.group(0).lower() for m in _cfg(name).finditer(text)})


def family_of(title: str) -> str | None:
    for name, spec in config("search_profiles")["families"].items():
        if _rx(tuple(spec["core"])).search(title):
            return name
    return None


# Student placements in other languages than the exclusion list knows, and legal assistant work.
NOT_A_CAREER_POST = re.compile(r"\b(stagiaire|stajyer|praktikant\w*|werkstudent\w*|paralegal)\b", re.I)


def prefilter(title: str) -> str | None:
    """Reason a title is out, or None if the posting deserves a full look."""
    if NOT_A_CAREER_POST.search(title):
        return "UNRELATED_FUNCTION"
    for reason, patterns in config("search_profiles")["excluded_titles"].items():
        if _rx(tuple(patterns)).search(title):
            return reason
    if family_of(title) or _cfg("adjacent").search(title):
        return None
    return "UNRELATED_TITLE"


# A site or quantity title is not a verdict by itself: with the full text there, the duties decide.
JUDGED_BY_DUTIES = ("SITE_ROLE", "QS_ROLE")
# The work the owner is looking for. Each group counts once, however often its words come back.
DUTIES: dict[str, str] = {
    "planning": r"schedul|\bplanning\b|critical path|look-?ahead|baseline|primavera|i[şs] program|planlama",
    "controls": r"project controls?|earned value|\bevm\b|\bkpis?\b|progress (report|measurement)|reporting|raporlama|proje kontrol",
    "cost": r"cost (control|management|forecast|report|plan)|budget|cash ?flow|\bforecast|b[üu]t[çc]e|maliyet|hakedi[şs]",
    "contracts": r"contract (administration|management)|\bclaims?\b|variations?\b|change (order|management)|s[öo]zle[şs]me|commercial management",
    "tender": r"\btender|\bbid\b|\brf[pq]\b|procurement strategy|ihale|teklif",
    "management": r"stakeholder|multi-?disciplin|project (management|delivery|governance)|proje y[öo]netimi|koordinasyon",
}
STRATEGIC = ("planning", "controls", "cost", "contracts", "tender")


def duties(text: str) -> set[str]:
    return {name for name, pattern in DUTIES.items() if re.search(pattern, text, re.I)}


def relevant(title: str) -> bool:
    """True when the text of the posting is worth keeping and reading."""
    return prefilter(title) in (None, *JUDGED_BY_DUTIES)


def areas() -> tuple[str, ...]:
    """The active search area: the SEARCH_AREAS variable if set, else search_profiles.yaml of the profile."""
    raw = [x.strip().upper() for x in os.environ.get("SEARCH_AREAS", "").split(",") if x.strip()]
    chosen = sorted(set(raw or config("search_profiles")["search_areas"]))
    if not set(chosen) <= {"ISTANBUL", "REMOTE", "ALL", *config("search_profiles")["regions"]}:
        raise ValueError("SEARCH_AREAS_UNKNOWN_NAME")
    return tuple(chosen)


def version() -> str:
    """Rules plus search area: changing either one scores the open postings again."""
    return f"{VERSION}:{'+'.join(areas())}"


def in_istanbul(location: str) -> bool:
    named = re.search(r"[iıİI]̇?stanbul", location, re.I)
    district = _cfg("istanbul_asia").search(location) or _cfg("istanbul_europe").search(location)
    return bool(named or district or not _cfg("other_turkish_cities").search(location))


def in_area(location: str, country: str | None, remote: bool) -> bool:
    active = areas()
    return (
        "ALL" in active
        or (country in active)
        or ("REMOTE" in active and remote)
        or ("ISTANBUL" in active and country == "TR" and in_istanbul(location))
    )


def region_of(location: str) -> str | None:
    if any(_cfg(k).search(location) for k in ("istanbul_asia", "istanbul_europe", "other_turkish_cities")):
        return "TR"
    for region, patterns in config("search_profiles")["regions"].items():
        if _rx(tuple(patterns)).search(location):
            return region
    return None


@dataclass
class Score:
    total: int = 0
    family: str | None = None
    country: str | None = None
    dims: dict[str, int] = field(default_factory=dict)
    rejected: list[str] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)

    @property
    def status(self) -> str:
        policy = config("policy")
        if self.rejected or self.total < policy["review_floor"]:
            return "FILTERED_OUT"
        blocking = {
            "SITE_SHARE_UNCLEAR",
            "LANGUAGE_REQUIREMENT",
            "UNKNOWN_LOCATION",
            "NEEDS_JD",
            "LICENCE_REQUIRED",
            "POSSIBLE_DUPLICATE",
            "OTHER_DISCIPLINE",
        }
        if self.total < policy["min_job_fit_score"] or blocking & set(self.flags):
            return "REVIEW_REQUIRED"
        return "SHORTLISTED"


def score(
    title: str,
    text: str,
    location: str,
    workplace: str | None,
    authorization: Callable[..., str | None] | None = None,
    salary: Callable[..., str | None] | None = None,
    fx: Any = None,
) -> Score:
    """`authorization` and `salary` look candidate answers up by country (private file and central answer bank)."""
    from .channels import interpret_work_authorization, posting_salary_below_floor

    s = Score(family=family_of(title), country=region_of(location))
    out = prefilter(title)
    if out in JUDGED_BY_DUTIES and len(text) >= FULL_TEXT and len(duties(text) & set(STRATEGIC)) >= 4:
        # commercial or controls work under a site or quantity title; heavy site or take-off work is rejected below
        if _hits("site_signals", text) < 2 and len(_cfg("quantity_signals").findall(text)) < 2:
            s.flags.append("TITLE_JUDGED_BY_DUTIES")
            out = None
    if out:
        s.rejected.append(out)
        return s
    where = f"{location} {workplace or ''}".lower()
    domain = _hits("domain_terms", f"{title}\n{text}")
    if domain < 2 and len(text) >= FULL_TEXT:
        s.rejected.append("OUT_OF_DOMAIN")
        return s
    # A title alone gives a provisional score for the review list. No document is final before the full text is there.
    if len(text) < FULL_TEXT:
        s.flags.append("NEEDS_JD")

    site, quantity = _hits("site_signals", text), len(_cfg("quantity_signals").findall(text))
    if site >= 3:
        s.rejected.append("SITE_FOCUS")
    elif site == 2:
        s.flags.append("SITE_SHARE_UNCLEAR")
    if quantity >= 4:  # mentioned throughout, so it is the job and not one duty among others
        s.rejected.append("QUANTITY_FOCUS")

    auth_status = "AUTHORIZED"
    if s.country != "TR":
        answer = authorization(s.country) if authorization else data("approved_answer_bank")[AUTHORIZATION]
        auth_status = interpret_work_authorization(answer)

    # Owner's rule: work permit, visa, citizenship, sponsorship and relocation never reject, never lower a score and
    # never hold a posting back. What the posting says is only shown.
    stated_no = bool(_cfg("no_sponsorship").search(text))
    unsaid_na = s.country == "NA" and auth_status != "AUTHORIZED"  # shown, never counted
    if s.country not in (None, "TR") and (stated_no or unsaid_na) and not _cfg("sponsorship").search(text):
        s.flags.append("NO_SPONSORSHIP_STATED")
    salary_answer = salary(s.country) if salary else data("approved_answer_bank").get(SALARY)
    if posting_salary_below_floor(text, salary_answer, fx=fx):
        s.rejected.append("BELOW_SALARY_FLOOR")
    if _has_hard_match(_cfg("language_requirement"), f"{title}\n{text}"):
        s.flags.append("LANGUAGE_REQUIREMENT")
    # A mandatory degree in another field is asked for and civil or construction is never named: a person decides.
    if _has_hard_match(_cfg("other_degree"), text) and not _cfg("own_degree").search(text):
        s.flags.append("OTHER_DISCIPLINE")
    if _has_hard_match(_cfg("mandatory_licence"), text):
        s.flags.append("LICENCE_REQUIRED")

    role = 40 if s.family else 26
    if not s.family:
        body = [n for n, spec in config("search_profiles")["families"].items() if _rx(tuple(spec["core"])).search(text)]
        role += min(8, 4 * len(body))
        s.family = body[0] if body else "PROJECT_CONTROLS_PMO"
    # The duties the text really names. A title alone says nothing about them, and repeating one word adds nothing.
    office = max(0, min(25, 9 + 4 * len(duties(text))) - 7 * site - 2 * min(quantity, 3))
    if len(text) < FULL_TEXT:
        office = max(office, 17)  # a missing text is unknown, not a mismatch; the cap below keeps it from ranking high
    # "Remote, Philippines" is still tied to a country we do not know; only an open remote job is not.
    place_left = re.sub(
        r"\b(remote|worldwide|anywhere|global(ly)?|international|hybrid|or|and)\b|[^\w]", "", location, flags=re.I
    )
    remote = "remote" in where and (s.country is not None or not place_left)
    if s.country == "TR":
        asia, europe = _cfg("istanbul_asia").search(location), _cfg("istanbul_europe").search(location)
        istanbul = re.search(r"i̇?stanbul", location, re.I)
        place = 15 if asia else 14 if europe or istanbul else 11
    elif remote and s.country in (None, "EU", "ME", "UK"):
        place = 11
    else:
        place = {"EU": 9, "UK": 9, "ME": 9, "ANZ": 8, "NA": 5}.get(s.country or "", 4)
    if not location.strip():
        s.flags.append("UNKNOWN_LOCATION")  # a person decides; the area filter needs a place to judge
    elif not in_area(location, s.country, remote):
        s.rejected.append("OUTSIDE_SEARCH_AREA")
    elif s.country is None and not remote:
        s.flags.append("UNKNOWN_LOCATION")
    if s.country != "TR":
        s.flags.append("WORK_AUTHORIZATION_QUESTION")
        if auth_status == "UNKNOWN":
            s.flags.append("WORK_AUTHORIZATION_UNCLEAR")
    years = [int(y) for y in re.findall(r"\b(\d{1,2})\s?\+?\s?(?:-\s?\d{1,2}\s?)?years", text, re.I) if int(y) <= 30]
    need = max(years, default=5)
    senior = 10 if need <= 8 else 7 if need <= 10 else 3 if need < 15 else 1
    if re.search(r"\b(director|vp|vice president|head of|principal)\b", title, re.I):
        senior = min(senior, 4)
    if need >= 10 or senior <= 4:
        s.flags.append("SENIORITY_UNCLEAR")
    if re.search(r"\b(junior|graduate|trainee|apprentice|entry)\b", title, re.I):
        senior = min(senior, 3)
    company = min(7, domain) + (3 if _cfg("preferred_sectors").search(f"{title}\n{text}") else 0)
    s.dims = {"role": role, "office": office, "location": place, "seniority": senior, "company": company}
    s.total = sum(s.dims.values())
    if "NEEDS_JD" in s.flags:
        s.total = min(s.total, 70)  # never a high match without the text to show for it
    return s


def run(conn: Conn) -> dict[str, int]:
    counts = {"SHORTLISTED": 0, "REVIEW_REQUIRED": 0, "FILTERED_OUT": 0}
    # New rules re-score what older rules judged. A person's own decision stays.
    conn.execute(
        """update job_postings j set status = 'NORMALIZED' where status in ('SHORTLISTED','REVIEW_REQUIRED','FILTERED_OUT')
           and not exists (select 1 from job_scores s where s.job_id = j.id and s.model_version = %s and s.description_hash = j.description_hash)
           and not exists (select 1 from audit_log a where a.entity_type = 'job_postings' and a.entity_id = j.id::text and a.event_code = 'MANUAL_OVERRIDE')""",
        (version(),),
    )
    # A new or changed work-authorization or salary answer re-scores affected postings; a person's own decision still stays.
    conn.execute(
        """update job_postings j set status = 'NORMALIZED' where status in ('SHORTLISTED','REVIEW_REQUIRED','FILTERED_OUT')
           and exists (select 1 from job_scores s where s.job_id = j.id and s.model_version = %(v)s
               and s.description_hash = j.description_hash and 'WORK_AUTHORIZATION_QUESTION' = any(s.flags)
               and s.evaluated_at < (select max(u.updated_at) from (select updated_at from answer_bank where key = %(k)s
                   union all select updated_at from answer_bank_scopes where key = %(k)s) u))
           and not exists (select 1 from audit_log a where a.entity_type = 'job_postings' and a.entity_id = j.id::text and a.event_code = 'MANUAL_OVERRIDE')""",
        {"v": version(), "k": AUTHORIZATION},
    )
    rows: list[dict[str, Any]] = conn.execute(
        """select j.*, s.type as provider, cv_by_email_refused(j.company_id) as refused from job_postings j
           join sources s on s.id = j.source_id where j.status = 'NORMALIZED' order by j.id for update of j skip locked"""
    ).fetchall()
    scored, states, trail = [], [], []
    from .channels import answer_lookup, competitive_salary_expectation, fetch_fx_rates
    from .channels import classify as channel_of

    now = version()
    authorization = answer_lookup(conn, AUTHORIZATION)
    salary = answer_lookup(conn, SALARY)
    fx = fetch_fx_rates() if rows else None
    fx_meta: dict[str, Any] = {"fx_date": fx.date, "fx_source": fx.source} if fx else {}
    for j in rows:
        s = score(j["title"], j["description"] or "", j["location"], j["workplace_type"], authorization, salary, fx=fx)
        if j["possible_duplicate_of"]:
            s.flags.append("POSSIBLE_DUPLICATE")
        reasons = s.rejected or (["LOW_SCORE"] if s.status == "FILTERED_OUT" else [])
        sal_answer = salary(s.country)
        sal_target = competitive_salary_expectation(j["description"] or "", sal_answer, fx=fx)
        target_meta: dict[str, Any] = {"salary_target": sal_target["formatted"]} if sal_target else {}
        dims = json.dumps(s.dims | {"country": s.country} | fx_meta | target_meta)
        scored.append((j["id"], now, j["description_hash"], s.total, dims, s.family, reasons, s.flags))
        way = channel_of(j | {"description": j["description"] or ""})
        states.append((s.status, *way, j["id"]))
        meta = json.dumps({"status": s.status, "score": s.total, "reasons": reasons})
        trail.append(("job_postings", str(j["id"]), "SCORED", meta, "engine"))
        counts[s.status] += 1
    # Sent in batches: one round trip per row is slow against a database on another continent.
    with conn.cursor() as cur:
        cur.executemany(
            """insert into job_scores (job_id, model_version, description_hash, total_score, dimensions, role_family, rejection_reasons, flags)
               values (%s,%s,%s,%s,%s,%s,%s,%s) on conflict (job_id, model_version, description_hash) do update set
               total_score = excluded.total_score, dimensions = excluded.dimensions, role_family = excluded.role_family,
               rejection_reasons = excluded.rejection_reasons, flags = excluded.flags, evaluated_at = now()""",
            scored,
        )
        cur.executemany("update job_postings set status = %s, channel = %s, channel_reason = %s where id = %s", states)
        cur.executemany(
            "insert into audit_log (entity_type, entity_id, event_code, safe_metadata, actor) values (%s,%s,%s,%s,%s)",
            trail,
        )
    conn.commit()
    return counts


def override(conn: Conn, job_id: int, status: str, actor: str, reason: str) -> None:
    """Manual decision on a borderline job. Always audited."""
    if status not in ("SHORTLISTED", "FILTERED_OUT") or not reason.strip():
        raise ValueError("OVERRIDE_NEEDS_STATUS_AND_REASON")
    if status == "SHORTLISTED" and not scalar(
        conn, "select length(coalesce(description, '')) >= %s from job_postings where id = %s", (FULL_TEXT, job_id)
    ):
        raise ValueError("FULL_TEXT_NEEDED")
    n = conn.execute(
        "update job_postings set status = %s where id = %s and status in ('REVIEW_REQUIRED','SHORTLISTED','FILTERED_OUT')",
        (status, job_id),
    ).rowcount
    if n != 1:
        raise LookupError("JOB_NOT_OVERRIDABLE")
    audit(conn, "job_postings", job_id, "MANUAL_OVERRIDE", {"status": status}, actor)
    if status == "SHORTLISTED":
        enqueue(conn, "tailor", job_id)
    else:
        from .discover import end_applications

        end_applications(conn, job_id)
    conn.commit()
