"""API, BROWSER or MANUAL: the one way an application may go out. When in doubt it is MANUAL."""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx

from operators.core.auth import is_restricted_url

from ..adapters.portal import support
from ..database import Conn
from ..settings import config, data
from . import career_source
from .fulltext import apply_address
from .sources import ACCOUNT_SYSTEMS


def portals() -> dict[str, Any]:
    out = config("application_channels")["browser_portals"] or {}
    for host, entry in out.items():
        proven = entry.get("checked") and entry.get("automation") == "ALLOWED" and entry.get("bot_check") == "NONE"
        if (
            not proven
            or not str(entry.get("terms_url", "")).startswith("https://")
            or is_restricted_url(f"https://{host}/")
        ):
            raise RuntimeError("PORTAL_ENTRY_NOT_PROVEN")
    return out


def classify(app: dict[str, Any]) -> tuple[str, str]:
    """`app` carries description, refused, provider and apply_url."""
    if apply_address(app["description"]) and not app["refused"]:
        return "API", "ADDRESS_NAMED_IN_POSTING"
    if support(app["provider"]) == "API_SUPPORTED":
        return "API", "AUTHORISED_API"
    url = app["apply_url"] or ""
    if is_restricted_url(url):
        return "MANUAL", "PLATFORM_FORBIDS_AUTOMATION"
    if (urlsplit(url).hostname or "").lower() in portals():
        return "BROWSER", "PORTAL_CHECKED"
    if any(re.search(career_source.CLOSED[name], url, re.I) for name in ACCOUNT_SYSTEMS):
        return "MANUAL", "ACCOUNT_REQUIRED"
    if support(app["provider"]) == "ASSISTED_BROWSER":
        return "MANUAL", "BOT_CHECK_ON_FORM"
    return "MANUAL", "PORTAL_NOT_CHECKED"


def run(conn: Conn, dry_run: bool) -> dict[str, int]:
    """Classifies every application that is still open. A wall met on the way (GATE_) stays."""
    counts = {"api": 0, "browser": 0, "manual": 0}
    for app in conn.execute(
        """select a.id, a.provider, a.channel, a.channel_reason, j.description, j.apply_url, cv_by_email_refused(a.company_id) as refused
           from applications a join job_postings j on j.id = a.job_id where a.dry_run = %s and a.channel_reason not like 'GATE\\_%%'
             and a.state in ('DOCUMENTS_READY','WAITING_USER_ANSWER','SUBMIT_READY','MANUAL_ONLY')""",
        (dry_run,),
    ).fetchall():
        channel, reason = classify(app)
        counts[channel.lower()] += 1
        if (channel, reason) != (app["channel"], app["channel_reason"]):
            conn.execute(
                "update applications set channel = %s, channel_reason = %s where id = %s", (channel, reason, app["id"])
            )
    conn.commit()
    return counts


def answer_lookup(conn: Conn, key: str) -> Callable[..., str | None]:
    """The candidate's approved answer for one key, by country and role. The order: what the owner wrote for this role or
    country, then the private profile file, then the general answer from the panel. Unknown stays None."""
    rows = conn.execute("select scope, value from answer_bank_scopes where key = %s", (key,)).fetchall()
    scoped = {str(r["scope"]): str(r["value"]) for r in rows}
    row = conn.execute("select value from answer_bank where key = %s", (key,)).fetchone()
    file = data("approved_answer_bank").get(key)
    general = str(file) if file is not None else (str(row["value"]) if row is not None else None)

    def lookup(country: str | None = None, role_family: str | None = None) -> str | None:
        for scope in (role_family and f"role:{role_family.upper()}", country and f"country:{country.upper()}"):
            if scope and scope in scoped:
                return scoped[scope]
        return general

    return lookup


_AUTH_NEEDS_PERMIT = re.compile(
    r"^(no|hay[ıi]r|false)\b|requires? (a )?(visa|work permit|sponsorship)|"
    r"(visa|work permit|blue card|sponsorship) (is )?(needed|required)|"
    r"need(s|ing)? (a )?(visa|work permit|sponsorship)|"
    r"willing to (relocate|obtain|apply|complete)|"
    r"(çalışma izni|vize|sponsorluk)\s*(gerekli|gerekiyor|lazım)|"
    r"not (currently )?authori[sz]ed|no (existing )?(work )?permit",
    re.I,
)
_AUTH_YES = re.compile(
    r"^(yes|evet|true)\b|\b(citizen|permanent resident|right to work|already authori[sz]ed|"
    r"legally authori[sz]ed|hold(s|ing)? (a )?(valid )?(work permit|eu blue card|residence permit))\b",
    re.I,
)


def interpret_work_authorization(answer: str | None) -> str:
    """Meaning of a candidate's work-authorization answer: AUTHORIZED, NEEDS_SPONSORSHIP, or UNKNOWN.

    Negative or permit-needed answers are matched before affirmative keywords so phrases such as
    'No, requires sponsorship' or 'EU Blue Card needed' are never misread as holding authorization.
    """
    text = (answer or "").strip()
    if not text:
        return "UNKNOWN"
    if _AUTH_NEEDS_PERMIT.search(text):
        return "NEEDS_SPONSORSHIP"
    if _AUTH_YES.search(text):
        return "AUTHORIZED"
    # Any other non-empty explicit answer from the owner is treated conservatively as needing permit verification.
    return "NEEDS_SPONSORSHIP"


_SALARY_CURRENCIES = {
    "$": "USD",
    "usd": "USD",
    "€": "EUR",
    "eur": "EUR",
    "£": "GBP",
    "gbp": "GBP",
    "tl": "TRY",
    "try": "TRY",
    "₺": "TRY",
    "aed": "AED",
    "sar": "SAR",
}
_SALARY_FLOOR_RE = re.compile(
    r"(?:min(?:imum)?|floor|en az)\D{0,24}([\$€£₺])?\s*(\d{1,3}(?:[.,]\d{3})+|\d{3,7})\s*(usd|eur|gbp|try|tl|aed|sar|[\$€£₺])?\s*"
    r"(?:/\s*|per\s+)?(month(?:ly)?|mo|ay(?:l[ıi]k)?|year(?:ly)?|annual(?:ly)?|yr|y[ıi]l(?:l[ıi]k)?)?",
    re.I,
)
_POSTED_SALARY_RE = re.compile(
    r"(?:[\$€£₺]\s*\d[\d.,]*(?:\s*[kK])?(?:\s*(?:-|–|to)\s*(?:[\$€£₺]\s*)?\d[\d.,]*(?:\s*[kK])?)?"
    r"|\d[\d.,]*(?:\s*[kK])?(?:\s*(?:usd|eur|gbp|try|tl|aed|sar)\b)?\s*(?:-|–|to)\s*\d[\d.,]*(?:\s*[kK])?\s*(?:usd|eur|gbp|try|tl|aed|sar)\b"
    r"|\d[\d.,]*(?:\s*[kK])?\s*(?:usd|eur|gbp|try|tl|aed|sar)\b)",
    re.I,
)


def _parse_amount(raw: str) -> float | None:
    s = raw.strip().lower()
    mult = 1000.0 if s.endswith("k") else 1.0
    if mult > 1.0:
        s = s[:-1].strip()
    if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", s):
        s = s.replace(",", "").replace(".", "")
    else:
        s = s.replace(",", "")
    try:
        return float(s) * mult
    except ValueError:
        return None


def _period_from(text: str) -> str | None:
    if re.search(
        r"\b(year(?:ly)?|annual(?:ly)?|per\s+year|p\.?a\.?|yr|y[ıi]l(?:l[ıi]k)?)\b|/\s*(yr|year)\b", text, re.I
    ):
        return "annual"
    if re.search(r"\b(month(?:ly)?|per\s+month|mo|ay(?:l[ıi]k)?)\b|/\s*(mo|month)\b", text, re.I):
        return "monthly"
    return None


def _basis_from(text: str) -> str | None:
    has_net = bool(re.search(r"\bnet\b", text, re.I))
    has_gross = bool(re.search(r"\b(gross|br[üu]t)\b", text, re.I))
    if has_net and not has_gross:
        return "net"
    if has_gross and not has_net:
        return "gross"
    return None


def parse_salary_floor(answer: str | None) -> tuple[float, str, str, str] | None:
    """Extract (monthly_amount, currency, basis) from a candidate's salary_expectation answer.

    Returns (amount, currency, period, basis) where period is 'monthly' or 'annual' and basis is 'net' or 'gross'.
    Returns None if the answer does not state an unambiguous numeric floor.
    """
    text = (answer or "").strip()
    if not text:
        return None
    m = _SALARY_FLOOR_RE.search(text)
    if not m:
        return None
    amount = _parse_amount(m.group(2))
    sym = (m.group(1) or m.group(3) or "").strip().lower()
    currency = _SALARY_CURRENCIES.get(sym)
    if amount is None or amount <= 0 or not currency:
        return None
    period = _period_from(m.group(4) or text)
    basis = _basis_from(text)
    if not period or not basis:
        return None
    return amount, currency, period, basis


@dataclass(frozen=True)
class FxSnapshot:
    """Verified exchange rates relative to 1 USD, with publication date and source."""

    base: str
    date: str
    source: str
    rates: dict[str, float]  # currency code -> units per 1 USD (e.g. {"EUR": 0.92, "TRY": 35.5})

    def convert(self, amount: float, src: str, dst: str) -> float | None:
        if src == dst:
            return amount
        r_src = 1.0 if src == self.base else self.rates.get(src)
        r_dst = 1.0 if dst == self.base else self.rates.get(dst)
        if not r_src or not r_dst or r_src <= 0 or r_dst <= 0:
            return None
        return amount * (r_dst / r_src)


_FX_CACHE: FxSnapshot | None = None
_FX_ATTEMPTED = False


def fetch_fx_rates(client: httpx.Client | None = None) -> FxSnapshot | None:
    """Fetch latest ECB reference FX rates (base USD) with date and source. Never reaches the network during tests."""
    global _FX_CACHE, _FX_ATTEMPTED
    if client is None and os.environ.get("PYTEST_CURRENT_TEST"):
        return None
    if client is None and _FX_ATTEMPTED:
        return _FX_CACHE
    if client is None:
        _FX_ATTEMPTED = True
    url = "https://api.frankfurter.app/latest?from=USD"
    try:
        own = client or httpx.Client(timeout=6, follow_redirects=False, headers={"User-Agent": "aky-job-engine/4"})
        try:
            r = own.get(url)
            if r.status_code != 200:
                return None
            payload = r.json()
        finally:
            if client is None:
                own.close()
        raw_rates = payload.get("rates")
        rate_date = str(payload.get("date") or "").strip()
        if not isinstance(raw_rates, dict) or not rate_date:
            return None
        rates = {str(k).upper(): float(v) for k, v in raw_rates.items() if isinstance(v, (int, float)) and v > 0}
        rates["USD"] = 1.0
        snap = FxSnapshot(base="USD", date=rate_date, source="ECB/frankfurter.app", rates=rates)
        if client is None:
            _FX_CACHE = snap
        return snap
    except Exception:
        return None


def posting_salary_below_floor(text: str, candidate_answer: str | None, fx: FxSnapshot | None = None) -> bool:
    """True only when the posting states an explicit salary upper bound in a matching (or FX-convertible) currency,
    explicit monthly/annual period, and matching net/gross basis that is strictly below the candidate's minimum floor.

    Unstated salaries, unconvertible currencies, or net-vs-gross mismatches are never rejected.
    """
    floor = parse_salary_floor(candidate_answer)
    if not floor or not text:
        return False
    floor_amount, floor_currency, floor_period, floor_basis = floor
    floor_monthly = floor_amount / 12.0 if floor_period == "annual" else floor_amount

    best_upper_monthly: float | None = None
    for m in _POSTED_SALARY_RE.finditer(text):
        snippet = m.group(0)
        around = text[max(0, m.start() - 60) : min(len(text), m.end() + 60)]
        cur_match = re.search(r"([\$€£₺]|\b(?:usd|eur|gbp|try|tl|aed|sar)\b)", snippet, re.I)
        if not cur_match:
            continue
        currency = _SALARY_CURRENCIES.get(cur_match.group(1).lower())
        if not currency:
            continue
        if currency != floor_currency and fx is None:
            continue
        period = _period_from(around)
        basis = _basis_from(around)
        if not period or basis != floor_basis:
            continue
        nums = [
            val
            for raw in re.findall(r"\d[\d.,]*(?:\s*[kK])?", snippet)
            if (val := _parse_amount(raw)) is not None and val > 0
        ]
        if not nums:
            continue
        upper = max(nums)
        if currency != floor_currency:
            assert fx is not None  # noqa: S101
            converted = fx.convert(upper, currency, floor_currency)
            if converted is None:
                continue
            upper = converted
        upper_monthly = upper / 12.0 if period == "annual" else upper
        if best_upper_monthly is None or upper_monthly > best_upper_monthly:
            best_upper_monthly = upper_monthly
    return best_upper_monthly is not None and best_upper_monthly < floor_monthly


def _round_salary(amount: float, period: str) -> int:
    step = 500 if period == "annual" else 50
    return int(round(amount / step) * step)


def competitive_salary_expectation(
    text: str,
    candidate_answer: str | None,
    fx: FxSnapshot | None = None,
    discount: float = 0.075,
) -> dict[str, Any] | None:
    """Compute a competitive expectation slightly below a posting's stated upper bound (5-10% of range width).

    Derived strictly from an explicit salary range in the public job posting. Returns None when no explicit range
    with currency and period is stated, or when the resulting target would fall below a comparable candidate floor.
    """
    if not text:
        return None
    floor = parse_salary_floor(candidate_answer)
    best: dict[str, Any] | None = None
    for m in _POSTED_SALARY_RE.finditer(text):
        snippet = m.group(0)
        around = text[max(0, m.start() - 60) : min(len(text), m.end() + 60)]
        cur_match = re.search(r"([\$€£₺]|\b(?:usd|eur|gbp|try|tl|aed|sar)\b)", snippet, re.I)
        if not cur_match:
            continue
        currency = _SALARY_CURRENCIES.get(cur_match.group(1).lower())
        period = _period_from(around)
        if not currency or not period:
            continue
        nums = [
            val
            for raw in re.findall(r"\d[\d.,]*(?:\s*[kK])?", snippet)
            if (val := _parse_amount(raw)) is not None and val > 0
        ]
        if len(nums) < 2:
            continue
        low, high = min(nums), max(nums)
        if high <= low:
            continue
        basis = _basis_from(around)
        target = _round_salary(high - (high - low) * discount, period)
        # Never propose a target below the candidate's country-scoped minimum floor when basis and FX are comparable.
        if floor:
            floor_amount, floor_currency, floor_period, floor_basis = floor
            if basis == floor_basis:
                floor_monthly = floor_amount / 12.0 if floor_period == "annual" else floor_amount
                target_in_floor_cur = (
                    float(target)
                    if currency == floor_currency
                    else (fx.convert(float(target), currency, floor_currency) if fx else None)
                )
                if target_in_floor_cur is not None:
                    target_monthly = target_in_floor_cur / 12.0 if period == "annual" else target_in_floor_cur
                    if target_monthly < floor_monthly:
                        # Lift to floor if the posting's upper bound itself meets the floor; otherwise reject range.
                        high_in_floor_cur = (
                            float(high)
                            if currency == floor_currency
                            else (fx.convert(float(high), currency, floor_currency) if fx else None)
                        )
                        if high_in_floor_cur is None:
                            continue
                        high_monthly = high_in_floor_cur / 12.0 if period == "annual" else high_in_floor_cur
                        if high_monthly < floor_monthly:
                            continue
                        floor_in_posting_cur = (
                            floor_monthly
                            if currency == floor_currency
                            else (fx.convert(floor_monthly, floor_currency, currency) if fx else None)
                        )
                        if floor_in_posting_cur is not None:
                            lifted = floor_in_posting_cur * (12.0 if period == "annual" else 1.0)
                            target = min(int(high), max(target, _round_salary(lifted, period)))
        label_basis = f" ({basis})" if basis else ""
        formatted = f"{target:,} {currency} / {period}{label_basis}"
        candidate = {
            "target": target,
            "currency": currency,
            "period": period,
            "basis": basis or "unspecified",
            "range_low": int(low),
            "range_high": int(high),
            "formatted": formatted,
        }
        if best is None or candidate["target"] > best["target"]:
            best = candidate
    return best


def resolve_answer(conn: Conn, key: str, *, country: str | None = None, role_family: str | None = None) -> str | None:
    return answer_lookup(conn, key)(country, role_family)


def sync_answers(conn: Conn) -> dict[str, int]:
    """Tells the bridge which answers the owner has approved: names only, never the answers. A job that waited only for
    answers that exist by now goes back into the queue."""
    bank = {k: v for k, v in data("approved_answer_bank").items() if not k.startswith("_")}
    bank |= {
        r["key"]: r["value"]
        for r in conn.execute("select key, value from answer_bank").fetchall()
        if bank.get(r["key"]) is None and r["key"] in bank
    }
    scoped_keys = {r["key"] for r in conn.execute("select distinct key from answer_bank_scopes").fetchall()}
    for key, value in bank.items():
        approved = value is not None or key in scoped_keys
        conn.execute(
            """insert into answer_keys (key, state) values (%s, %s) on conflict (key) do update set state = excluded.state, updated_at = now()
               where answer_keys.state <> excluded.state""",
            (key, "APPROVED" if approved else "ASK_OWNER"),
        )
    conn.execute("delete from answer_keys where not key = any(%s)", (list(bank),))
    conn.execute(
        """update form_questions q set answered_at = now() from answer_keys k
           where q.answered_at is null and k.key = q.answer_key and k.state = 'APPROVED'"""
    )
    back = conn.execute(
        """update manual_actions m set resolved_at = now() where m.reason = 'AGENT_QUESTION' and m.resolved_at is null
             and exists (select 1 from form_questions q where q.application_id = m.application_id)
             and not exists (select 1 from form_questions q where q.application_id = m.application_id and q.answered_at is null)"""
    ).rowcount
    conn.commit()
    approved_count = sum(v is not None or k in scoped_keys for k, v in bank.items())
    return {"approved": approved_count, "missing": len(bank) - approved_count, "jobs_back": back}
