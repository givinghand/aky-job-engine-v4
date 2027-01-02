from __future__ import annotations

import hashlib
import json
import os
import re
import unicodedata
from dataclasses import dataclass
from typing import Any

from ..adapters import documents as docs
from ..adapters.portal import support
from ..adapters.storage import Storage, storage
from ..database import Conn, audit, one, scalar
from ..log import error_code, log
from ..models import Line
from ..settings import Settings, config, data
from ..state.idempotency import enqueue, fail, finish, lease
from ..state.transitions import transition
from . import compose, cv_score, letters, validate
from .classify import FULL_TEXT, version
from .requirements import SKILLS, extract

TEMPLATE = "v18-role-3"
PDF, DOCX = "application/pdf", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def load_job(conn: Conn, job_id: int) -> dict[str, Any]:
    return one(
        conn,
        """select j.*, c.legal_name as company, s.total_score, coalesce(s.role_family, 'PROJECT_CONTROLS_PMO') as role_family, s.dimensions->>'country' as country, s.flags, src.type as provider
        from job_postings j join companies c on c.id = j.company_id join sources src on src.id = j.source_id
        join lateral (select * from job_scores where job_id = j.id order by evaluated_at desc, id desc limit 1) s on true where j.id = %s""",
        (job_id,),
    )


def seed_facts(conn: Conn) -> int:
    rows = data("achievements")
    for f in rows:
        conn.execute(
            """insert into candidate_facts (fact_id, employer, project, statement, amounts, source_ref, claim_type, approved)
               values (%s,%s,%s,%s,%s,%s,%s,true) on conflict (fact_id) do update set statement = excluded.statement,
               amounts = excluded.amounts, source_ref = excluded.source_ref""",
            (
                f["fact_id"],
                f.get("employer"),
                f.get("role"),
                f["text"],
                sorted(validate.numbers(f.get("heading", "") + " " + f["text"])),
                f["source_ref"],
                f["type"],
            ),
        )
    conn.commit()
    return len(rows)


def file_stem(company: str, title: str, job_id: int) -> str:
    """[Name]_[Company]_[Title]_J[posting], plain letters so that every portal accepts it. The posting number keeps
    two postings with the same company and title apart."""

    def part(text: str, size: int) -> str:
        plain = unicodedata.normalize("NFKD", text.replace("ı", "i")).encode("ascii", "ignore").decode()
        return re.sub(r"[^A-Za-z0-9]+", "_", plain)[:size].strip("_") or "Application"

    return f"{data('writing')['file_name']}_{part(company, 40)}_{part(title, 60)}_J{job_id}"


def _input_hash(job: dict[str, Any], s: Settings) -> str:
    parts = [
        job["description_hash"],
        job["role_family"],
        TEMPLATE,
        version(),
        json.dumps(compose.facts(), sort_keys=True),
        json.dumps(data("career_profile"), sort_keys=True),
        s.candidate_email,
        s.candidate_phone,
        json.dumps(config("ats_terms"), sort_keys=True),
    ]
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()


@dataclass(frozen=True)
class Pack:
    files: dict[str, tuple[bytes, str]]  # kind -> content, media type
    hashes: dict[str, str]
    content_hash: str
    report: dict[str, Any]
    fact_map: list[dict[str, Any]]
    requirements: dict[str, Any]


def render(s: Settings, title: str, company: str, text: str, family: str, letter: list[Line] | None = None) -> Pack:
    """The documents for one posting, in memory. The same input gives the same text and the same PDF. `letter` is the
    one written for this pack; a pack from before the detailed letter has none and gets the short one again."""
    req = extract(title, text)
    policy = config("policy")
    doc = compose.cv(family, req, s, title, text)
    letter = letter or compose.letter(company, compose.target_title(title), family, req)
    report = validate.document(doc, letter, title, text, company)
    want = validate.flat(doc)
    # V18 stays complete, so a long set of posting terms is made to fit by a slightly smaller size, down to 9.5 pt.
    while True:
        for size, squeeze in ((10, 1.0), (9.8, 0.98), (9.5, 0.96)):
            pdf = docs.cv_pdf(doc, size, squeeze)
            fits = "TOO_MANY_PAGES" not in docs.check_pdf(pdf, want, policy["cv_max_pages"])
            if fits:
                break
        if fits or not doc.role_note:
            break
        doc.role_note = doc.role_note[:-1]  # the page limit wins over the added lines
        want = validate.flat(doc)
    words = len(" ".join(want).split())
    added = [t for terms in doc.added.values() for t in terms]
    l_pdf, c_docx, l_docx = docs.letter_pdf(doc, letter), docs.cv_docx(doc), docs.letter_docx(doc, letter)
    errors = report["errors"] + docs.check_pdf(pdf, want, policy["cv_max_pages"]) + docs.check_docx(c_docx, want)
    errors += [f"LETTER_{e}" for e in docs.check_pdf(l_pdf, [x.text for x in letter], 1)]
    if not {u for _, u in doc.contact if u} <= docs.links(pdf):
        errors.append("LINK_LOST")
    target = compose.target_title(title)
    if not docs.names(pdf, [target]):
        errors.append("CV_WRONG_TARGET")
    if not docs.names(l_pdf, [company, target]):
        errors.append("LETTER_WRONG_TARGET")
    if not s.dry_run and not (s.candidate_email and s.candidate_phone):
        errors.append("CONTACT_DETAILS_MISSING")
    report |= {
        "errors": sorted(set(errors)),
        "passed": not errors,
        "words": words,
        "over_word_budget": words > policy["cv_word_budget"],
        "basis": "POSTING_TEXT",
        "added_terms": added,
        "terms_without_experience": doc.focus_terms,
        "keyword_coverage": round(len(req.matched) / max(1, len(req.matched) + len(req.gaps)), 3),
    }
    report["quality"] = cv_score.score(doc, req, f"{title}\n{text}", errors, report["over_word_budget"])
    lines = [*doc.role_note, *doc.impacts, *(b for r in doc.roles for b in r.bullets), *letter]
    files = {
        "cv_pdf": (pdf, PDF),
        "cv_docx": (c_docx, DOCX),
        "cover_letter_pdf": (l_pdf, PDF),
        "cover_letter_docx": (l_docx, DOCX),
    }
    return Pack(
        files=files,
        hashes={k: hashlib.sha256(raw).hexdigest() for k, (raw, _) in files.items()},
        content_hash=hashlib.sha256("\n".join([*want, *(x.text for x in letter)]).encode()).hexdigest(),
        report=report,
        fact_map=[
            {"text_sha": hashlib.sha256(x.text.encode()).hexdigest()[:16], "fact_ids": x.fact_ids} for x in lines
        ],
        requirements={"matched": req.matched, "gaps": [SKILLS[k][1] for k in req.gaps]},
    )


def keep_files(conn: Conn, store: Storage, variant_id: int, paths: dict[str, str], pack: Pack) -> None:
    """Stores the files in the private bucket and writes down what lies where."""
    for kind, path in paths.items():
        raw, mime = pack.files[kind]
        store.put(path, raw, mime)
        conn.execute(
            """insert into cv_files (variant_id, kind, path, sha256, bytes) values (%s,%s,%s,%s,%s) on conflict (variant_id, kind)
               do update set path = excluded.path, sha256 = excluded.sha256, bytes = excluded.bytes, stored_at = now(), deleted_at = null, missing_since = null,
               damaged_at = null""",
            (variant_id, kind, path, pack.hashes[kind], len(raw)),
        )
    conn.execute(
        "update cv_variants set storage_keys = storage_keys || %s::jsonb, file_hashes = file_hashes || %s::jsonb where id = %s",
        (json.dumps(paths), json.dumps({k: pack.hashes[k] for k in paths}), variant_id),
    )


def build(conn: Conn, s: Settings, job: dict[str, Any], store: Storage) -> dict[str, Any]:
    """One CV variant per posting text. The same input returns the variant that already exists."""
    h = _input_hash(job, s)
    old = conn.execute("select * from cv_variants where job_id = %s and input_hash = %s", (job["id"], h)).fetchone()
    if old:  # the text went back to an earlier wording: that pack is right again
        if old["files_deleted_at"]:
            from . import packs

            try:
                packs.restore(conn, s, store, old["id"])
            except packs.PackError:  # nobody applied with it, so a new version may take its place
                conn.execute(
                    "update cv_variants set input_hash = input_hash || ':replaced' where id = %s", (old["id"],)
                )
                old = None
    if old:
        return one(
            conn, "update cv_variants set job_revision = %s where id = %s returning *", (job["revision"], old["id"])
        )
    if len(job["description"] or "") < FULL_TEXT:
        raise ValueError("FULL_TEXT_NEEDED")  # a title gives no criteria to tailor to
    title, text, family = job["title"], job["description"] or "", job["role_family"]
    letter: list[Line] | None = letters.compose_letter(
        job["company"], compose.target_title(title), family, extract(title, text), text
    )[0]
    if letter and letters.checked(letter, job["company"], title):  # the short one stands in, never an unchecked one
        letter = None
    pack = render(s, title, job["company"], text, family, letter)
    number = scalar(conn, "select coalesce(max(version), 0) + 1 from cv_variants where job_id = %s", (job["id"],))
    stem = file_stem(job["company"], compose.target_title(title), job["id"])
    paths = {}
    for kind in pack.files:
        name, ext = kind.rsplit("_", 1)
        shown = f"{stem}_CV" if name == "cv" else f"{stem}_Cover_Letter"
        paths[kind] = f"jobs/{job['id']}/v{number}/{shown}.{ext}"
    given = {
        "title": title,
        "company": job["company"],
        "text": text,
        "family": family,
        "template": TEMPLATE,
        "letter": [[x.text, x.fact_ids] for x in letter or []],
        "rules": version(),
        "profile_version": os.environ.get("AKY_PROFILE_VERSION", ""),
        "engine_commit": os.environ.get("GITHUB_SHA", ""),
    }
    row = one(
        conn,
        """insert into cv_variants (job_id, version, profile, fact_map, requirements, content_hash, input_hash, ats_validation, passed, job_revision, master_sha256, build_input)
        values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) returning *""",
        (
            job["id"],
            number,
            family,
            json.dumps(pack.fact_map),
            json.dumps(pack.requirements),
            pack.content_hash,
            h,
            json.dumps(pack.report),
            pack.report["passed"],
            job["revision"],
            validate.master_hash(),
            json.dumps(given),
        ),
    )
    keep_files(conn, store, row["id"], paths, pack)
    # the owner's own wording of the letter stays with the posting; its file is made from it in this same run
    conn.execute(
        """update cv_variants set letter_edited = (select o.letter_edited from cv_variants o where o.job_id = %(j)s
               and o.id <> %(i)s order by o.version desc limit 1) where id = %(i)s""",  # the latest choice, also "none"
        {"j": job["id"], "i": row["id"]},
    )
    audit(
        conn, "cv_variants", row["id"], "CV_BUILT", {"passed": pack.report["passed"], "errors": pack.report["errors"]}
    )
    return one(conn, "select * from cv_variants where id = %s", (row["id"],))


def reopen_stale(conn: Conn, dry_run: bool) -> int:
    """The posting changed after its CV was built: build again, as long as nobody applied or is applying."""
    rows = conn.execute(
        """select a.id, a.job_id from applications a join job_postings j on j.id = a.job_id join cv_variants v on v.id = a.cv_variant_id
           where a.dry_run = %s and a.state in ('MANUAL_ONLY','DOCUMENTS_READY','WAITING_USER_ANSWER') and j.status = 'SHORTLISTED'
             and (v.job_revision <> j.revision or v.file_hashes = '{}' or v.quarantined_at is not null)
             and not exists (select 1 from job_leases l where l.job_id = j.id and l.dry_run = a.dry_run and l.state in ('ACTIVE','UNCERTAIN'))""",
        (dry_run,),
    ).fetchall()
    for r in rows:
        transition(conn, "applications", r["id"], "TAILORING")
        enqueue(conn, "tailor", r["job_id"])
    conn.commit()
    return len(rows)


def run(conn: Conn, s: Settings, limit: int = 15, store: Storage | None = None) -> dict[str, int]:
    seed_facts(conn)
    reopen_stale(conn, s.dry_run)
    # Also covers the first live run: jobs that so far only have a simulated application.
    # Every shortlisted posting gets its documents: no share per company and none per day. Direct channels first,
    # then Türkiye, then the best score; what does not fit in this run stays queued for the next one.
    for r in conn.execute(
        """select j.id from job_postings j join lateral (select total_score, dimensions->>'country' as country from job_scores
             where job_id = j.id order by evaluated_at desc, id desc limit 1) sc on true
           where j.status = 'SHORTLISTED' and j.duplicate_of is null and length(coalesce(j.description, '')) >= %(t)s
             and not exists (select 1 from applications a where a.job_id = j.id and a.dry_run = %(d)s)
           order by (j.channel = 'API') desc, (sc.country = 'TR') desc nulls last, sc.total_score desc, j.id""",
        {"d": s.dry_run, "t": FULL_TEXT},
    ).fetchall():
        enqueue(conn, "tailor", r["id"])
    conn.commit()
    files = store or storage(s)
    counts = {"cv_built": 0, "cv_failed": 0, "errors": 0}
    # A posting that turns out to be closed does not use up the batch.
    while sum(counts.values()) < limit and (batch := lease(conn, "tailor", 1)):
        work = batch[0]
        try:
            job = load_job(conn, work["entity_id"])
            if job["status"] != "SHORTLISTED" or len(job["description"] or "") < FULL_TEXT:
                finish(conn, work["id"])
                conn.commit()
                continue
            app = one(
                conn,
                """insert into applications (job_id, company_id, dry_run, provider, submission_mode) values (%s,%s,%s,%s,%s)
                on conflict (job_id, candidate_id, submission_intent, dry_run) do update set updated_at = now() returning *""",
                (job["id"], job["company_id"], s.dry_run, job["provider"], support(job["provider"])),
            )
            if app["state"] not in ("TAILORING", "DOCUMENTS_FAILED"):
                finish(conn, work["id"])  # already past this step, a changed posting never reopens an application
                conn.commit()
                continue
            if app["state"] == "DOCUMENTS_FAILED":
                transition(conn, "applications", app["id"], "TAILORING")
            cv = build(conn, s, job, files)
            transition(
                conn,
                "applications",
                app["id"],
                "DOCUMENTS_READY" if cv["passed"] else "DOCUMENTS_FAILED",
                cv_variant_id=cv["id"],
            )
            finish(conn, work["id"])
            conn.commit()
            counts["cv_built" if cv["passed"] else "cv_failed"] += 1
        except Exception as exc:
            conn.rollback()
            fail(conn, work, exc)
            conn.commit()
            counts["errors"] += 1
            log("tailor", "failed", entity_id=work["entity_id"], error_code=error_code(exc))
    return counts
