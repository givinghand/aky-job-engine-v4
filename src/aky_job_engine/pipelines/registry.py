"""The register of target companies in the profile, loaded as staging data. A register entry never proves an open job or a hiring entity."""

from __future__ import annotations

import hashlib
import json

from ..database import Conn, audit
from ..settings import data
from .discover import key


def load(conn: Conn) -> dict[str, int]:
    """Idempotent: an unchanged entry is not written again. No row is ever deleted here."""
    checks = {r["catalog_id"]: r for r in data("registry_verification")}
    # Shorter than the register's name, so that every entity carrying it is covered.
    match = data("writing")["registry_match"]
    counts = {"new": 0, "changed": 0, "same": 0}
    known = {
        r["catalog_id"]: r["record_hash"] for r in conn.execute("select catalog_id, record_hash from company_registry")
    }
    for r in data("company_registry"):
        check = checks.get(r["catalog_id"], {})
        digest = hashlib.sha256(json.dumps([r, check], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        if known.get(r["catalog_id"]) == digest:
            counts["same"] += 1
            continue
        refused = r["email_policy"].startswith("NO_CV_BY_EMAIL")
        conn.execute(
            """insert into company_registry (catalog_id, name, group_key, priority, record, record_hash, match_key, email_policy,
                 source_status, evidence, checked_at) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
               on conflict (catalog_id) do update set name = excluded.name, group_key = excluded.group_key, priority = excluded.priority,
                 record = excluded.record, record_hash = excluded.record_hash, match_key = excluded.match_key, email_policy = excluded.email_policy,
                 source_status = excluded.source_status, evidence = excluded.evidence, checked_at = excluded.checked_at, imported_at = now()""",
            (
                r["catalog_id"], r["name"], r["group_key"], r["priority"], json.dumps(r, ensure_ascii=False), digest,
                match.get(r["catalog_id"]) or key(r["name"]), "NO_CV_BY_EMAIL" if refused else "NORMAL",
                check.get("source_status", "UNVERIFIED"), json.dumps(check, ensure_ascii=False), check.get("checked_at"),
            ),
        )  # fmt: skip
        counts["changed" if r["catalog_id"] in known else "new"] += 1
    if counts["new"] or counts["changed"]:
        audit(conn, "company_registry", "all", "REGISTRY_LOADED", counts)
    conn.commit()
    return counts
