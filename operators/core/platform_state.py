"""The platform names, wall codes and health reports that the operator and the bridge share (docs/CHANNELS.md)."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit

from .bridge_client import BridgeError

# a wall the operator met -> what it reports about the platform
WALL_STATUS = {
    "LOGIN_REQUIRED": "AUTH_REQUIRED",
    "MFA": "MFA_REQUIRED",
    "CAPTCHA": "CAPTCHA_REQUIRED",
    "ACCESS_DENIED": "ACCESS_NOT_PERMITTED",
}
PERSON_NEEDED = {*WALL_STATUS.values(), "SESSION_EXPIRED", "ACCOUNT_RESTRICTED"}
DETAIL_CODES = (
    "EXTERNAL_ATS_REDIRECT",
    "ASSESSMENT_OR_VIDEO_REQUIRED",
    "JOB_FORM_MISMATCH",
    "FORM_CHANGED",
    "UNSUPPORTED_FILE_FORMAT",
)
_PLATFORMS = (
    ("linkedin", r"(^|\.)linkedin\.com$"),
    ("kariyer.net", r"(^|\.)kariyer\.net$"),
    ("indeed", r"(^|\.)indeed\.(com|com\.tr)$"),
    ("glassdoor", r"(^|\.)glassdoor\.(com|com\.tr|co\.uk)$"),
)


def platform_key(url: str) -> str:
    """The same name as aky.platform_of() in the database."""
    if url.lower().startswith("mailto:"):
        return "email"
    host = (urlsplit(url).hostname or "").lower()
    for name, rx in _PLATFORMS:
        if re.search(rx, host):
            return name
    return "company:" + host.removeprefix("www.")


def handoff_code(code: str, detail: str) -> str:
    """The specific code of the contract when the driver knows it, else the general one."""
    specific = detail.split(":", 1)[0]
    if specific in DETAIL_CODES and (code == "FORM_NOT_UNDERSTOOD" or specific == "FORM_CHANGED"):
        return specific
    return code


def tell(bridge: Any, platform: str, status: str) -> None:
    """Platform health for the other runs and operators. A report that fails never changes what happened to a job."""
    report = getattr(bridge, "report_platform", None)
    if report is None:
        return
    try:
        report(platform, status)
    except BridgeError:
        pass
