"""Where an application may be submitted. Listing postings through a public API is not permission to apply through it."""

from __future__ import annotations

from typing import Protocol

from ..settings import config


class Portal(Protocol):
    def submit(self, application_id: int, files: dict[str, str]) -> str: ...


class SimulatedPortal:
    def submit(self, application_id: int, files: dict[str, str]) -> str:
        if not files.get("cv_pdf"):
            raise RuntimeError("CV_MISSING")
        return f"SIM-APP-{application_id}"


# Provider type -> adapter with a documented, authorised candidate submission API. None exists today.
AUTHORISED: dict[str, Portal] = {}


def support(provider: str) -> str:
    entry = config("policy")["portal_support"].get(provider)
    declared = entry["class"] if entry else "UNSUPPORTED"
    # Configuration alone cannot switch on automatic submission: an adapter must exist too.
    return "MANUAL_ONLY" if declared == "API_SUPPORTED" and provider not in AUTHORISED else declared
