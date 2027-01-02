"""What the application list sorts by (category, seniority, sector) and the letter of every prepared posting.

Both work from what is already stored. Nothing is sent, no CV is touched, and a letter the owner edited is never replaced:
the owner's text stands next to the written one and is only scored again.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from ..adapters import documents as docs
from ..adapters.storage import Storage
from ..database import Conn, audit, one, scalar
from ..log import error_code, log
from ..models import Line
from ..settings import Settings
from . import classify, compose, letters, tailor
from .requirements import extract

LETTERS = "letter-3"

# Title words weigh five times the duties in the text. The first category wins a tie.
CATEGORIES: dict[str, str] = {
    "CONTROLS_OFFICE": r"\bpmo\b|project controls?|proje kontrol|\bplann?ing\b|planlama|schedul|i[şs] program|technical office|teknik ofis|"
    r"cost (control|engineer|analy|plann)|maliyet|b[üu]t[çc]e|value engineering|de[ğg]er m[üu]hendis|primavera|earned value|progress report",
    "COMMERCIAL_CONTRACTS": r"commercial|ticari|contracts?\b|s[öo]zle[şs]me|\bclaims?\b|tender|ihale|\bbid\b|proposal|teklif|procurement|sat[ıi]n ?alma|tedarik|variation|dispute",
    "PROJECT_ENGINEERING": r"project manag|proje y[öo]net|proje m[üu]d[üu]r|program(me)? manag|engineering manag|m[üu]hendislik y[öo]net|\bepcm?\b|as/?rs|"
    r"warehouse automation|depo otomasyon|intralogist|intralojisti|industrial automation|end[üu]striyel otomasyon|data cent(er|re)|veri merkezi|end[üu]striyel tesis|project lead|proje lideri",
    "CONSULTANCY_TECHNICAL": r"consult|dan[ıi][şs]man|design coordinat|tasar[ıi]m koordina|supervision|kontroll[üu]k|m[üu][şs]avir|technical manag|teknik m[üu]d[üu]r|teknik y[öo]neti",
}
# Checked in this order: the most senior wording in a title wins.
SENIORITY: tuple[tuple[str, str], ...] = (
    (
        "EXECUTIVE",
        r"\b(ceo|cfo|coo|cto)\b|chief \w+ officer|vice president|\bvp\b|genel m[üu]d[üu]r(?! yard)|genel m[üu]d[üu]r yard|\bpartner\b",
    ),
    ("DIRECTOR", r"director|direkt[öo]r|\bhead of\b|b[öo]l[üu]m ba[şs]kan|grup ba[şs]kan"),
    (
        "SENIOR_MANAGER",
        r"senior (\w+ ){0,3}manager|\bsr\.? (\w+ ){0,3}manager|k[ıi]demli (\w+ ){0,3}(m[üu]d[üu]r|y[öo]netici)",
    ),
    (
        "LEAD_CHIEF",
        r"assistant manager|m[üu]d[üu]r yard[ıi]mc|\blead\b|\bchief\b|[şs]efi?\b|team leader|tak[ıi]m lideri|ekip lideri",
    ),
    ("MANAGER", r"manager|m[üu]d[üu]r|y[öo]netici"),
    ("SUPERVISOR", r"supervisor|s[üu]perviz[öo]r"),
    ("JUNIOR", r"\bjunior\b|\bjr\b|graduate|trainee|intern\b|stajyer|yeni mezun|asistan|assistant engineer"),
    ("SENIOR", r"\bsenior\b|\bsr\b|k[ıi]demli|principal"),
    ("SPECIALIST", r"specialist|uzman"),
    ("ENGINEER", r"engineer|m[üu]hendis"),
)
SECTORS: dict[str, str] = {
    "EPC/EPCM": r"\bepcm?\b",
    "Otomatik depo ve intralojistik": r"as/?rs|warehouse automation|intralogist|intralojisti|material handling|otomatik depo|depo otomasyon",
    "Endüstriyel otomasyon": r"industrial automation|end[üu]striyel otomasyon|\bscada\b",
    "Veri merkezi": r"data cent(er|re)|veri merkezi",
    "Enerji": r"\benergy\b|enerji|power plant|santral|renewable|yenilenebilir",
    "Altyapı": r"infrastructure|altyap[ıi]|\brail\b|metro\b|highway|otoyol|k[öo]pr[üu]|tunnel|t[üu]nel",
    "Endüstriyel tesis": r"industrial (plant|facilit)|end[üu]striyel tesis|fabrika|manufacturing",
    "Danışmanlık": r"consultancy|consulting|dan[ıi][şs]manl[ıi]k",
    "İnşaat": r"construction|in[şs]aat|contractor|m[üu]teahhit|taahh[üu]t",
}


def category(title: str, text: str) -> tuple[str, list[str]]:
    scores = {
        name: 5 * len(re.findall(p, title, re.I)) + min(8, len(re.findall(p, text, re.I)))
        for name, p in CATEGORIES.items()
    }
    best = max(scores, key=lambda k: scores[k])
    if not scores[best]:
        return "CONSULTANCY_TECHNICAL", []
    return best, [k for k, v in scores.items() if k != best and v >= 4]


def seniority(title: str) -> str:
    # "İ" lowers to two characters in Python; a plain "i" keeps the Turkish words matchable.
    plain = title.replace("İ", "i")
    return next((name for name, p in SENIORITY if re.search(p, plain, re.I)), "UNKNOWN")


def sectors(company: str, title: str, text: str) -> list[str]:
    head = f"{company}\n{title}"
    return [n for n, p in SECTORS.items() if re.search(p, head, re.I) or len(re.findall(p, text, re.I)) >= 2][:3]


def side(location: str) -> str | None:
    """Which side of Istanbul, when the posting names a district."""
    if classify._cfg("istanbul_asia").search(location):
        return "ASIA"
    return "EUROPE" if classify._cfg("istanbul_europe").search(location) else None


def work_model(workplace: str | None, location: str, title: str) -> str | None:
    text = f"{workplace or ''} {location} {title}".lower()
    for name, p in (
        ("HYBRID", r"hybrid|hibrit"),
        ("REMOTE", r"remote|uzaktan"),
        ("ONSITE", r"on-?site|ofiste|i[şs] yerinde"),
    ):
        if re.search(p, text):
            return name
    return None


def describe(conn: Conn) -> int:
    rows = conn.execute(
        """select j.id, j.title, j.description, j.location, j.workplace_type, c.legal_name as company from job_postings j
           join companies c on c.id = j.company_id
           where j.duplicate_of is null and j.category is null and j.status in ('SHORTLISTED','REVIEW_REQUIRED')"""
    ).fetchall()
    for r in rows:
        text, where = r["description"] or "", r["location"] or ""
        main, tags = category(r["title"], text)
        conn.execute(
            """update job_postings set category = %s, category_tags = %s, seniority = %s, sectors = %s, city_side = %s,
               work_model = %s where id = %s""",
            (
                main,
                tags,
                seniority(r["title"]),
                sectors(r["company"], r["title"], text),
                side(where),
                work_model(r["workplace_type"], where, r["title"]),
                r["id"],
            ),
        )
    conn.commit()
    return len(rows)


DUE = """select v.id, v.job_id, v.build_input, v.storage_keys, v.letter_edited, j.title, j.description, j.location, c.legal_name as company,
        coalesce(s.role_family, 'PROJECT_CONTROLS_PMO') as role_family, v.letter_info->>'v' as done
    from cv_variants v join job_postings j on j.id = v.job_id join companies c on c.id = j.company_id
    left join lateral (select role_family from job_scores where job_id = j.id order by evaluated_at desc, id desc limit 1) s on true
    where v.passed and v.files_deleted_at is null and v.storage_keys <> '{}' and j.status <> 'CLOSED'
      and v.version = (select max(x.version) from cv_variants x where x.job_id = v.job_id and x.passed)
      and v.letter_info->>'v' is distinct from %(v)s
      -- a pack that went out stays as it was sent
      and not exists (select 1 from applications a where a.job_id = v.job_id and not a.dry_run
          and a.state in ('SUBMITTING','SUBMITTED_UNVERIFIED','APPLIED_CONFIRMED'))
    order by v.job_id desc limit %(n)s"""


def _version() -> str:
    """The rules of the letter and the Turkish sentences: either one changing writes the letters again."""
    tr = json.dumps(letters.turkish_facts(), sort_keys=True, ensure_ascii=False)
    return f"{LETTERS}:{hashlib.sha256(tr.encode()).hexdigest()[:8]}"


def put_letter(conn: Conn, s: Settings, store: Storage, row: dict[str, Any], lines: list[Line]) -> None:
    """Writes the letter files of a pack under a new name, so that no saved link or cache can give the old letter."""
    title, text = row["title"], row["description"] or ""
    doc = compose.cv(row["role_family"], extract(title, text), s, title, text)
    files = {
        "cover_letter_pdf": (docs.letter_pdf(doc, lines), tailor.PDF),
        "cover_letter_docx": (docs.letter_docx(doc, lines), tailor.DOCX),
    }
    if docs.check_pdf(files["cover_letter_pdf"][0], [x.text for x in lines], 2):
        raise ValueError("LETTER_FILE_UNREADABLE")
    mark = hashlib.sha256("\n".join(x.text for x in lines).encode()).hexdigest()[:8]
    old = {k: v for k, v in row["storage_keys"].items() if k in files}
    paths = {}
    for kind, path in old.items():
        stem, ext = path.rsplit(".", 1)
        paths[kind] = f"{re.sub(r'_r[0-9a-f]{8}$', '', stem)}_r{mark}.{ext}"
    pack = tailor.Pack(files, {k: hashlib.sha256(r).hexdigest() for k, (r, _) in files.items()}, "", {}, [], {})
    tailor.keep_files(conn, store, row["id"], paths, pack)
    for kind, path in old.items():
        if path != paths[kind]:
            store.delete(path)


def write_one(conn: Conn, s: Settings, store: Storage, row: dict[str, Any], stamp: str) -> None:
    title, text, family = row["title"], row["description"] or "", row["role_family"]
    shown = compose.target_title(title)
    req = extract(title, text)
    lines, language = letters.compose_letter(row["company"], shown, family, req, text, row["location"] or "")
    errors = letters.checked(lines, row["company"], title)
    body = letters.plain(lines)
    mark = letters.quality(body, row["company"], shown, req, language, f"{title}\n{text}")
    info = {"v": stamp, "errors": errors} | mark
    if errors:  # a letter that fails the gate is not offered; the old files stay
        conn.execute("update cv_variants set letter_info = %s where id = %s", (json.dumps(info), row["id"]))
        conn.commit()
        return
    given = [[x.text, x.fact_ids] for x in lines]
    if row["letter_edited"] is not None or (row["build_input"] or {}).get("edited_sha"):
        # The files carry the owner's wording. The new automatic letter is kept for the day the owner goes back to it.
        conn.execute(
            "update cv_variants set build_input = build_input || %s::jsonb where id = %s",
            (json.dumps({"letter_auto": given}), row["id"]),
        )
    elif (row["build_input"] or {}).get("letter") != given:  # the files of this pack still carry another letter
        content = hashlib.sha256(
            "\n".join([*validate_flat(compose.cv(family, req, s, title, text)), *(x.text for x in lines)]).encode()
        ).hexdigest()
        put_letter(conn, s, store, row, lines)
        conn.execute(
            "update cv_variants set content_hash = %s, build_input = build_input || %s::jsonb where id = %s",
            (content, json.dumps({"letter": given}), row["id"]),
        )
    conn.execute(
        """update cv_variants set letter_text = %s, letter_short = %s, letter_language = %s, letter_info = %s where id = %s""",
        (body, letters.short(lines), language, json.dumps(info), row["id"]),
    )
    audit(conn, "cv_variants", row["id"], "LETTER_WRITTEN", {"score": mark["score"], "language": language})
    conn.commit()


def validate_flat(doc: Any) -> list[str]:
    from .validate import flat

    return flat(doc)


EDITS = """select v.*, j.title, j.description, c.legal_name as company,
        coalesce(s.role_family, 'PROJECT_CONTROLS_PMO') as role_family
    from cv_variants v join job_postings j on j.id = v.job_id join companies c on c.id = j.company_id
    left join lateral (select role_family from job_scores where job_id = j.id order by evaluated_at desc, id desc limit 1) s on true
    where v.passed and v.files_deleted_at is null and v.storage_keys <> '{}' and v.quarantined_at is null
      and v.version = (select max(x.version) from cv_variants x where x.job_id = v.job_id and x.passed)
      and letter_pending(v.id)"""


def new_version(conn: Conn, s: Settings, store: Storage, row: dict[str, Any]) -> None:
    """The owner's wording, or the way back from it, as a new version of the pack: the same CV files, new letter files,
    new paths. The version before keeps its files as they were."""
    edited = row["letter_edited"]
    given = dict(row["build_input"] or {})
    title = given.get("title") or row["title"]
    company = given.get("company") or row["company"]
    text = given.get("text") or row["description"] or ""
    family = given.get("family") or row["role_family"]
    auto = given.get("letter_auto") or given.get("letter") or []
    mark = None
    if edited is None:
        lines = [Line(t, ids) for t, ids in auto] or letters.compose_letter(
            company, compose.target_title(title), family, extract(title, text), text
        )[0]
        given.pop("edited_sha", None)
        given.pop("letter_auto", None)
    else:
        lines = [Line(p.strip(), ["closing"]) for p in re.split(r"\n\s*\n", edited) if p.strip()]
        language = "tr" if compose.is_turkish(edited) else "en"
        mark = letters.quality(
            edited, company, compose.target_title(title), extract(title, text), language, f"{title}\n{text}"
        )
        given["letter_auto"] = auto
        given["edited_sha"] = hashlib.sha256(edited.encode()).hexdigest()
    given["letter"] = [[x.text, x.fact_ids] for x in lines]
    pack = tailor.render(s, title, company, text, family, lines)
    if docs.check_pdf(pack.files["cover_letter_pdf"][0], [x.text for x in lines], 2):
        raise ValueError("LETTER_FILE_UNREADABLE")

    number = scalar(conn, "select coalesce(max(version), 0) + 1 from cv_variants where job_id = %s", (row["job_id"],))
    paths, hashes, files = {}, {}, {}
    for kind, path in row["storage_keys"].items():
        name = re.sub(r"_r[0-9a-f]{8}(?=\.[a-z]+$)", "", path.rsplit("/", 1)[-1])
        paths[kind] = f"jobs/{row['job_id']}/v{number}/{name}"
        if kind.startswith("cv_"):  # the CV does not change: the very same bytes
            raw, mime = store.get(path), tailor.PDF if kind == "cv_pdf" else tailor.DOCX
            if hashlib.sha256(raw).hexdigest() != row["file_hashes"].get(kind):
                raise ValueError("CV_FILE_CHANGED")
        else:
            raw, mime = pack.files[kind]
        files[kind] = (raw, mime)
        hashes[kind] = hashlib.sha256(raw).hexdigest()

    # the input hash moves on, so that the same posting and profile lead to this version and not to the one before
    conn.execute("update cv_variants set input_hash = input_hash || ':replaced-' || id where id = %s", (row["id"],))
    new = one(
        conn,
        """insert into cv_variants (job_id, version, profile, fact_map, requirements, content_hash, input_hash, ats_validation,
               passed, job_revision, master_sha256, build_input, letter_text, letter_short, letter_language, letter_info,
               letter_edited, letter_edited_info, held_by)
           select job_id, %(n)s, profile, fact_map, requirements, %(content)s, %(input)s, ats_validation, passed,
               job_revision, master_sha256, %(given)s, letter_text, letter_short, letter_language, letter_info,
               letter_edited, %(mark)s, held_by from cv_variants where id = %(old)s returning id""",
        {
            "n": number,
            "content": pack.content_hash,
            "input": row["input_hash"],
            "given": json.dumps(given),
            "mark": None if mark is None else json.dumps(mark),
            "old": row["id"],
        },
    )
    tailor.keep_files(conn, store, new["id"], paths, tailor.Pack(files, hashes, "", {}, [], {}))
    conn.execute(
        """update applications set cv_variant_id = %s, updated_at = now() where cv_variant_id = %s
           and state not in ('SUBMITTING','SUBMITTED_UNVERIFIED','APPLIED_CONFIRMED')""",
        (new["id"], row["id"]),
    )
    audit(conn, "cv_variants", new["id"], "LETTER_VERSION", {"version": number, "edited": edited is not None})


def score_edits(conn: Conn, s: Settings, store: Storage) -> int:
    """The owner's wording: scored, and made a new version so that PDF, copied text and extension say the same."""
    done = 0
    for r in conn.execute(EDITS).fetchall():
        try:
            new_version(conn, s, store, r)
            conn.commit()
            done += 1
        except Exception as exc:  # one posting stops no other
            conn.rollback()
            log("letters", "edit_failed", entity_id=r["job_id"], error_code=error_code(exc))
    return done


def numbers(conn: Conn) -> dict[str, Any]:
    """Counts only, for the run's public log: what the application page holds."""
    base = """with x as (select a.*, j.category, j.seniority, v.letter_text, v.letter_language, v.letter_info
        from assisted_jobs() a join job_postings j on j.id = a.job_id
        left join lateral (select * from cv_variants c where c.job_id = a.job_id and c.passed and c.files_deleted_at is null
          and c.storage_keys <> '{}' order by version desc limit 1) v on true where a.application_status = 'NOT_APPLIED')"""
    totals = (
        base  # noqa: S608
        + """ select count(*) as open, count(*) filter (where documents_ready) as cv, count(letter_text) as letters,
        count(*) filter (where letter_language = 'tr') as letters_tr,
        count(*) filter (where letter_info->'errors' <> '[]') as letters_refused,
        round(avg((letter_info->>'score')::int) filter (where letter_text is not null)) as letter_score_average,
        count(*) filter (where drafts_ready) as drafts, count(*) filter (where contacts_ready) as with_contact from x"""
    )
    got = dict(one(conn, totals))
    got["letter_score_average"] = int(got["letter_score_average"] or 0)
    for key in ("category", "seniority"):
        rows = conn.execute(base + f" select coalesce({key}, 'NONE') as k, count(*) as n from x group by 1").fetchall()  # noqa: S608
        got[key] = {r["k"]: r["n"] for r in rows}
    return got


def run(conn: Conn, s: Settings, store: Storage, limit: int = 80) -> dict[str, int]:
    counts = {"described": describe(conn), "letters": 0, "letters_failed": 0}
    stamp = _version()
    for row in conn.execute(DUE, {"v": stamp, "n": limit}).fetchall():
        try:
            write_one(conn, s, store, row, stamp)
            counts["letters"] += 1
        except Exception as exc:  # one posting stops no other
            conn.rollback()
            counts["letters_failed"] += 1
            log("letters", "failed", entity_id=row["job_id"], error_code=error_code(exc))
    counts["edits_scored"] = score_edits(conn, s, store)  # after the written ones, so the owner's wording wins
    waiting = f"select count(*) from ({DUE}) x"  # noqa: S608
    counts["letters_waiting"] = int(scalar(conn, waiting, {"v": stamp, "n": 10_000}) or 0)
    return counts
