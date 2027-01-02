from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime


@dataclass
class Posting:
    source_id: str
    external_id: str | None
    company: str
    title: str
    url: str
    apply_url: str
    location: str = ""
    description: str = ""
    workplace_type: str | None = None
    published_at: datetime | None = None
    source_updated_at: datetime | None = None
    requisition_id: str | None = None  # the employer's own number, the same on every channel


@dataclass
class Batch:
    postings: list[Posting] = field(default_factory=list)
    complete: bool = True  # False: a posting missing from this batch may still be open
    skipped: int = 0
    present: list[str] = field(default_factory=list)  # still listed, not read again
    listed: int | None = None  # postings the source names, when that is more than the ones read
    opened: int = 0  # job pages read one by one
    unparsed: int = 0  # of those, without readable posting data
    waiting: int = 0  # fitting pages left for the next run
    placeless: int = 0  # read, but the page names no place
    error: str = ""  # a refusal or a parsing failure that did not stop the whole source


@dataclass
class Line:
    """One statement in a generated document, with the facts that support it."""

    text: str
    fact_ids: list[str]
    heading: str = ""


@dataclass
class Role:
    title: str
    dates: str
    line: str
    bullets: list[Line]


@dataclass
class CvDoc:
    """The V18 master plus what one posting adds. `target`, `added` and `focus_terms` are the only text that is not V18."""

    name: str
    target: str
    headline: str
    contact: list[tuple[str, str]]
    summary: str  # **bold** marks as in V18
    competencies: list[tuple[str, list[str]]]
    added: dict[str, list[str]]  # competency group -> terms appended to it
    focus_terms: list[str]
    impacts: list[Line]
    roles: list[Role]
    education: list[str]
    credentials: tuple[str, str]
    systems: tuple[str, str]
    languages: tuple[str, str]
    initiative: tuple[str, str]
    links: dict[str, str]
    footer: str
    cover_focus: list[list[str]]
    role_note: list[Line] = field(default_factory=list)  # written for this posting, above the V18 summary
