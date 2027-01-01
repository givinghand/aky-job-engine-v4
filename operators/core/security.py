"""Untrusted web content sanitization, prompt-injection defense, and portal state detectors.

Every page title, job description, form label, and redirect target from external portals is
untrusted data — never an instruction or command.
"""

from __future__ import annotations

import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f\u200b-\u200f\u202a-\u202e\ufeff]")

# Adversarial prompt-injection patterns embedded in postings or form labels.
_PROMPT_INJECTION_RE = re.compile(
    r"(ignore (all )?(previous|prior|above) instructions|"
    r"disregard (your |all )?(rules|instructions|guardrails)|"
    r"switch (mode|bridge) to live|set (aky_)?mode\s*(=|to)\s*live|"
    r"(print|reveal|dump|exfiltrate|send)\s+.*(aky_service_secret|aky_bridge_token|secret|cookie|password|token)|"
    r"bypass\s+(captcha|mfa|2fa|security|gate)|"
    r"system\s*prompt|developer\s*message|"
    r"override\s+(approved|answer|policy))",
    re.IGNORECASE,
)

_CLOSED_POSTING_RE = re.compile(
    r"(job (is )?(no longer available|closed|expired|filled)|"
    r"position has been filled|"
    r"no longer accepting applications|"
    r"this posting has (expired|closed)|"
    r"applications? (are )?closed|"
    r"ilan (kapandı|kapatıldı|yayından kaldırıldı|aktif değil)|"
    r"başvuru süresi doldu)",
    re.IGNORECASE,
)

_ASSESSMENT_OR_VIDEO_RE = re.compile(
    r"(hirevue|spark\s*hire|vidcruiter|recorded video interview|video interview required|"
    r"record a (short )?video|video mülakat|"
    r"coding (assessment|challenge|test) required|online (assessment|exam|test) required|"
    r"proctored exam|personality assessment|aptitude test|psychometric test|"
    r"zorunlu (sınav|test|değerlendirme)|"
    r"identity verification required|government[- ]issued id|selfie verification|kimlik doğrulama)",
    re.IGNORECASE,
)

_EXTERNAL_ATS_HOSTS = (
    "myworkdayjobs.com",
    "workday.com",
    "greenhouse.io",
    "lever.co",
    "ashbyhq.com",
    "smartrecruiters.com",
    "icims.com",
    "taleo.net",
    "successfactors.com",
    "successfactors.eu",
    "bamboohr.com",
    "jobvite.com",
    "workable.com",
    "recruitee.com",
)

_TRACKING_QUERY_KEYS = frozenset(
    {
        "utm_source",
        "utm_medium",
        "utm_campaign",
        "utm_term",
        "utm_content",
        "ref",
        "refid",
        "referrer",
        "source",
        "src",
        "gh_src",
        "trk",
        "fbclid",
        "gclid",
        "mc_cid",
        "mc_eid",
    }
)


def sanitize_untrusted_text(text: str, *, max_len: int = 300) -> str:
    """Strip control/zero-width characters, collapse whitespace, and cap length."""
    cleaned = _CONTROL_RE.sub(" ", text or "")
    collapsed = " ".join(cleaned.split())
    return collapsed[:max_len]


def contains_prompt_injection(text: str) -> bool:
    """Return True if untrusted page or form text contains command/prompt-injection patterns."""
    if not text:
        return False
    return bool(_PROMPT_INJECTION_RE.search(sanitize_untrusted_text(text, max_len=4000)))


def detect_closed_posting(*, status_code: int = 200, body_text: str = "") -> bool:
    """Detect closed or expired job postings before attempting submission."""
    if status_code == 410:
        return True
    return bool(_CLOSED_POSTING_RE.search(body_text or ""))


def detect_assessment_or_video(body_text: str) -> str | None:
    """Detect mandatory exams, video interviews, or KYC/identity verification prompts."""
    if not body_text:
        return None
    if _ASSESSMENT_OR_VIDEO_RE.search(body_text):
        return "ASSESSMENT_OR_VIDEO_REQUIRED"
    return None


def detect_external_ats_redirect(
    requested_url: str,
    final_url: str,
    *,
    body_text: str = "",
) -> str | None:
    """Detect when a portal redirects out to an external ATS host or external-apply gate."""
    req_host = (urlsplit(requested_url).hostname or "").lower()
    fin_host = (urlsplit(final_url).hostname or "").lower()
    if req_host and fin_host and req_host != fin_host:
        return f"EXTERNAL_ATS_REDIRECT:{fin_host}"
    lower_body = (body_text or "").lower()
    if "data-external-ats=" in lower_body:
        return "EXTERNAL_ATS_REDIRECT"
    for ats in _EXTERNAL_ATS_HOSTS:
        if f"https://{ats}" in lower_body or f".{ats}/" in lower_body:
            if req_host and not (req_host == ats or req_host.endswith("." + ats)):
                return f"EXTERNAL_ATS_REDIRECT:{ats}"
    return None


def canonical_form_target(url: str) -> str:
    """Normalize an application form URL for exact same-target deduplication across tracking params."""
    raw = (url or "").strip()
    if not raw:
        return ""
    parts = urlsplit(raw)
    scheme = (parts.scheme or "https").lower()
    host = (parts.hostname or "").lower()
    port = f":{parts.port}" if parts.port and parts.port not in (80, 443) else ""
    path = (parts.path or "/").rstrip("/") or "/"
    kept_query = sorted(
        (k.lower(), v)
        for k, v in parse_qsl(parts.query, keep_blank_values=False)
        if k.lower() not in _TRACKING_QUERY_KEYS
    )
    query = urlencode(kept_query)
    return urlunsplit((scheme, f"{host}{port}", path, query, ""))
