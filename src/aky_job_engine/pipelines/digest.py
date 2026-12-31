"""One e-mail to the owner: for this posting this CV. It goes only to the owner's own address, also in DRY_RUN."""

from __future__ import annotations

import os
from typing import Any

from ..adapters.gmail import File, Mail
from ..adapters.storage import Storage
from ..database import Conn, audit, scalar
from ..log import error_code, log
from ..settings import Settings
from ..state.idempotency import DefiniteFailure

PER_MAIL = 8
SOURCES = {"alert:linkedin": "LinkedIn", "alert:kariyer.net": "kariyer.net"}


def enabled() -> bool:
    return os.environ.get("APPLY_DIGEST_ENABLED", "").strip().lower() == "true"


def waiting(conn: Conn, dry_run: bool) -> list[dict[str, Any]]:
    return conn.execute(
        """select a.id, j.id as job_id, j.title, j.url, j.apply_url, j.location, j.source_id, c.legal_name as company,
                  v.storage_keys, v.ats_validation, s.total_score,
                  (select count(*) from outreach o where o.application_id = a.id) as mails
           from applications a join job_postings j on j.id = a.job_id join companies c on c.id = a.company_id
           join cv_variants v on v.id = a.cv_variant_id
           join lateral (select total_score from job_scores where job_id = j.id order by evaluated_at desc, id desc limit 1) s on true
           where a.state = 'MANUAL_ONLY' and a.dry_run = %s and j.status = 'SHORTLISTED' and v.job_revision = j.revision and v.file_hashes <> '{}'
             and not exists (select 1 from audit_log l where l.entity_type = 'applications' and l.entity_id = a.id::text
                             and l.event_code = 'DIGEST_SENT' and l.occurred_at > v.created_at)
           order by s.total_score desc, a.id limit %s""",
        (dry_run, PER_MAIL),
    ).fetchall()


def compose(rows: list[dict[str, Any]], dry_run: bool) -> tuple[str, str]:
    lines = ["Bu ilanlar için CV hazır. Bağlantıyı açın, ekteki aynı numaralı CV'yi yükleyip başvurun.", ""]
    for i, r in enumerate(rows, 1):
        report = r["ats_validation"] or {}
        lines += [
            f"{i}. {r['title']} | {r['company']}",
            f"   Kaynak: {SOURCES.get(r['source_id'], 'Şirketin kariyer sayfası')}, uygunluk puanı: {r['total_score']}",
            f"   İlan: {r['url']}",
        ]
        if r["apply_url"] != r["url"]:
            lines.append(f"   Şirketin kendi sayfası: {r['apply_url']}")
        if terms := report.get("terms_without_experience"):
            lines.append(f"   İlanın istediği, kayıtlı deneyimde olmayan terimler: {', '.join(terms)}")
        lines.append("")
    if dry_run:
        lines.append("Motor deneme modunda: firmalara hiçbir başvuru veya e-posta gitmedi.")
    return f"{len(rows)} ilan için CV hazır", "\n".join(lines)


def run(conn: Conn, s: Settings, mail: Mail, store: Storage) -> dict[str, int]:
    if not enabled() or not s.candidate_email:
        return {"mailed": 0}
    if s.kill_switch or scalar(conn, "select global_state = 'STOPPED' from automation_state"):
        return {"mailed": 0}
    rows: list[dict[str, Any]] = []
    files: list[File] = []
    for r in waiting(conn, s.dry_run):
        keys = r["storage_keys"]
        try:
            pair: list[File] = [
                (f"{len(rows) + 1}_{keys[k].rsplit('/', 1)[-1]}", store.get(keys[k]), "application/pdf")
                for k in ("cv_pdf", "cover_letter_pdf")
            ]
        except Exception as exc:  # a CV built before the file store existed
            log("digest", "file_missing", entity_id=r["id"], error_code=error_code(exc))
            continue
        rows.append(r)
        files += pair
    if not rows:
        return {"mailed": 0}
    subject, body = compose(rows, s.dry_run)
    try:
        mail.send(s.candidate_email, subject, body, f"digest:{rows[0]['id']}-{len(rows)}", files=tuple(files))
    except DefiniteFailure as exc:
        log("digest", "failed", error_code=error_code(exc))
        return {"mailed": 0}
    for r in rows:
        audit(conn, "applications", r["id"], "DIGEST_SENT")
    conn.commit()
    return {"mailed": len(rows)}
