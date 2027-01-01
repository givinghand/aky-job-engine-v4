from __future__ import annotations

from typing import Any

from ..database import Conn, one, scalar
from ..settings import Settings, config


def metrics(conn: Conn) -> dict[str, Any]:
    m = one(
        conn,
        """select
        (select count(*) from job_postings) as jobs_discovered,
        (select count(*) from job_postings where status = 'DUPLICATE') as jobs_duplicate,
        (select count(*) from job_postings where status = 'CLOSED') as jobs_closed,
        (select count(*) from job_postings where status = 'SHORTLISTED') as qualified_75plus,
        (select count(*) from job_postings where status = 'REVIEW_REQUIRED') as review_required,
        (select count(distinct job_id) from job_scores where rejection_reasons && array['SITE_ROLE','QS_ROLE','SITE_FOCUS','QUANTITY_FOCUS']) as roles_rejected_site_qs,
        (select count(distinct job_id) from cv_variants where passed) as customized_cvs_generated,
        (select count(*) from cv_variants) as cv_total,
        (select count(*) from cv_variants where passed) as cv_passed,
        (select count(*) from sources where health in ('OK','DEGRADED')) as sources_working,
        (select count(*) from manual_actions where resolved_at is null and not dry_run) as manual_open_live,
        (select count(*) from manual_actions where resolved_at is null and dry_run) as manual_open_dry""",
    )
    for name, dry in (("live", False), ("dry", True)):
        m |= {
            f"{k}_{name}": v
            for k, v in one(
                conn,
                """select
            (select count(*) from applications where dry_run = %(d)s and state = 'APPLIED_CONFIRMED') as applications_confirmed,
            (select count(*) from applications where dry_run = %(d)s and state in ('MANUAL_ONLY','WAITING_USER_ANSWER')) as assisted_required,
            (select count(*) from outreach where dry_run = %(d)s and sent_at is not null) as outreach_sent,
            (select count(*) from inbox_events where dry_run = %(d)s and classification in ('REPLY','INTERVIEW','REJECTION','OPT_OUT')) as outreach_replies,
            (select count(*) from inbox_events where dry_run = %(d)s and classification = 'INTERVIEW') as interviews,
            (select count(*) from inbox_events where dry_run = %(d)s and classification = 'REJECTION') as rejections""",
                {"d": dry},
            ).items()
        }
    return m


def portal_counts(conn: Conn) -> dict[str, int]:
    from ..adapters.portal import support

    out = {"AUTO_SUPPORTED": 0, "ASSISTED": 0, "MANUAL_ONLY": 0, "UNSUPPORTED": 0}
    names = {"API_SUPPORTED": "AUTO_SUPPORTED", "ASSISTED_BROWSER": "ASSISTED"}
    for provider in config("policy")["portal_support"]:
        cls = support(provider)
        out[names.get(cls, cls)] += 1
    return out


def markdown(conn: Conn) -> str:
    m, p = metrics(conn), portal_counts(conn)
    asof = scalar(conn, "select to_char(now() at time zone 'Europe/Istanbul', 'YYYY-MM-DD HH24:MI')")
    rows = [
        ("Gerçek ilan (benzersiz kayıt)", m["jobs_discovered"] - m["jobs_duplicate"]),
        ("Mükerrer ilan", m["jobs_duplicate"]),
        ("Uygun ilan (75+)", m["qualified_75plus"]),
        ("İnceleme bekleyen ilan", m["review_required"]),
        ("Saha/metraj odaklı diye elenen", m["roles_rejected_site_qs"]),
        ("Kapanan ilan", m["jobs_closed"]),
        ("CV + ön yazı üretilen ilan", m["customized_cvs_generated"]),
        ("CV kalite geçiş oranı", f"{100 * m['cv_passed'] // m['cv_total']}%" if m["cv_total"] else "-"),
        ("Çalışan ilan kaynağı", m["sources_working"]),
        ("Portal türü: AUTO_SUPPORTED / ASSISTED / MANUAL_ONLY / UNSUPPORTED", " / ".join(str(v) for v in p.values())),
    ]
    split = [
        ("Onaylı başvuru", "applications_confirmed"),
        ("Elle işlem bekleyen başvuru", "assisted_required"),
        ("Gönderilen e-posta", "outreach_sent"),
        ("Yanıt", "outreach_replies"),
        ("Mülakat", "interviews"),
        ("Ret", "rejections"),
        ("Açık istisna", "manual_open"),
    ]
    out = [
        f"Durum veritabanından okundu: {asof} (İstanbul)",
        "",
        "| Ölçüm | Değer |",
        "|---|---:|",
        *(f"| {k} | {v} |" for k, v in rows),
        "",
        "| Yan etki | GERÇEK | Simülasyon (DRY_RUN) |",
        "|---|---:|---:|",
        *(f"| {k} | {m[c + '_live']} | {m[c + '_dry']} |" for k, c in split),
    ]
    return "\n".join(out)


def by_source(conn: Conn, fit: bool = True) -> str:
    rows = conn.execute("""select s.id, s.health, s.last_error_code, count(distinct j.id) as jobs, count(distinct j.id) filter (where j.status = 'SHORTLISTED') as fit,
        max(sc.total_score) as best from sources s left join job_postings j on j.source_id = s.id
        left join job_scores sc on sc.job_id = j.id group by s.id, s.health, s.last_error_code order by fit desc, jobs desc""").fetchall()
    if not fit:
        return "\n".join(
            ["| Kaynak | Sağlık | İlan |", "|---|---|---:|"]
            + [
                f"| {r['id']} | {r['health']}{' ' + r['last_error_code'] if r['last_error_code'] else ''} | {r['jobs']} |"
                for r in rows
            ]
        )
    return "\n".join(
        [
            "| Kaynak | Sağlık | İlan | Uygun | En iyi puan |",
            "|---|---|---:|---:|---:|",
            *(
                f"| {r['id']} | {r['health']}{' ' + r['last_error_code'] if r['last_error_code'] else ''} | {r['jobs']} | {r['fit']} | {r['best'] if r['best'] is not None else '-'} |"
                for r in rows
            ),
        ]
    )


def _cell(t: str) -> str:
    return t.replace("|", "/").replace("\n", " ").replace("<", "&lt;").replace("[", "(").replace("]", ")")[:90]


def shortlist(conn: Conn, n: int = 20, status: str = "SHORTLISTED") -> str:
    """Public posting data only: company, title, place, score, link."""
    rows = conn.execute(
        """select c.legal_name, j.title, j.location, s.total_score, j.url from job_postings j join companies c on c.id = j.company_id
        join lateral (select total_score from job_scores where job_id = j.id order by evaluated_at desc, id desc limit 1) s on true
        where j.status = %s order by s.total_score desc, j.id limit %s""",
        (status, n),
    ).fetchall()

    return "\n".join(
        [
            "| Puan | Şirket | İlan | Yer |",
            "|---:|---|---|---|",
            *(
                f"| {r['total_score']} | {_cell(r['legal_name'])} | [{_cell(r['title'])}]({r['url']}) | {_cell(r['location'])} |"
                for r in rows
            ),
        ]
    )


def home(conn: Conn) -> str:
    """Every posting in Türkiye that got a full look, whatever the verdict."""
    rows = conn.execute("""select j.title, j.location, j.status, j.url, c.legal_name, s.total_score, s.rejection_reasons, s.flags from job_postings j
        join companies c on c.id = j.company_id join lateral (select * from job_scores where job_id = j.id order by evaluated_at desc, id desc limit 1) s on true
        where s.dimensions->>'country' = 'TR' and not s.rejection_reasons && array['UNRELATED_TITLE','UNRELATED_FUNCTION'] order by s.total_score desc, j.id limit 20""").fetchall()
    if not rows:
        return "Türkiye ilanı yok."
    return "\n".join(
        [
            "| Puan | Durum | Şirket | İlan | Neden |",
            "|---:|---|---|---|---|",
            *(
                f"| {r['total_score']} | {r['status']} | {_cell(r['legal_name'])} | [{_cell(r['title'])}]({r['url']}) | {', '.join(r['rejection_reasons'] or r['flags']) or '-'} |"
                for r in rows
            ),
        ]
    )


def health(conn: Conn, s: Settings) -> list[str]:
    """Codes for everything that needs attention. Empty means healthy."""
    out = []
    checks = {
        # Monday to Saturday schedule, so a quiet Sunday is normal: allow 36 hours.
        "DISCOVER_STALE": "select not exists (select 1 from workflow_runs where workflow = 'discover' and exit_status = 'OK' and finished_at > now() - interval '36 hours')",
        "ALL_SOURCES_FAILING": "select exists (select 1 from sources where permitted) and not exists (select 1 from sources where health in ('OK','DEGRADED'))",
        "SOURCE_FAILED": "select exists (select 1 from sources where permitted and health = 'FAILED')",
        "WORK_OLDER_THAN_24H": "select exists (select 1 from work_queue where state in ('PENDING','LEASED') and created_at < now() - interval '24 hours' and run_after < now())",
        "WORK_DEAD": "select exists (select 1 from work_queue where state = 'DEAD')",
        "RECEIPT_WAITING_4H": "select exists (select 1 from applications where not dry_run and state = 'SUBMITTED_UNVERIFIED' and submitted_at < now() - interval '4 hours')",
        "SIDE_EFFECT_UNCERTAIN": "select exists (select 1 from outbox where state = 'UNCERTAIN')",
        "GMAIL_REAUTH_NEEDED": "select exists (select 1 from manual_actions where reason = 'GMAIL_REAUTHORISE' and resolved_at is null)",
        "SCHEDULE_SLOT_FAILED": "select exists (select 1 from schedule_slots where state = 'FAILED' and slot > now() - interval '24 hours')",
        "SCHEDULER_SILENT": "select scheduler_enabled and coalesce(scheduler_seen_at, '-infinity') < now() - interval '30 minutes' from automation_state",
        "LEASE_UNCERTAIN": "select exists (select 1 from job_leases where state = 'UNCERTAIN')",
        "MOTOR_FAILING": "select exists (select 1 from motor_status() where effective = 'FAILING')",
        "BATCH_WAITING_2H": "select exists (select 1 from batches b join motor_runs r on r.id = b.motor_run_id where b.state = 'OPEN' and coalesce(r.finished_at, r.started_at) < now() - interval '2 hours')",
        "CV_ARCHIVE_FAILED": "select exists (select 1 from cv_archives where state = 'FAILED')",
        "CV_ARCHIVE_LATE": "select exists (select 1 from cv_packs k join applications a on a.id = k.application_id where k.protected_by = 'ARCHIVE_PENDING' and a.updated_at < now() - interval '24 hours')",
        "STORAGE_OVER_80_PERCENT": "select coalesce((select sum(bytes) from (select distinct on (area) bytes from storage_samples order by area, id desc) x), 0) > 800000000",
        "KILL_SWITCH_ON": "select global_state = 'STOPPED' from automation_state",
        "DB_OVER_70_PERCENT": "select pg_database_size(current_database()) > 350000000",
        "DB_OVER_85_PERCENT": "select pg_database_size(current_database()) > 425000000",
    }
    for code, sql in checks.items():
        if scalar(conn, sql):
            out.append(code)
    return out


def cost(conn: Conn) -> str:
    """Measured engine time. GitHub bills whole jobs, setup included, so the billing page stays the reference."""
    rows = conn.execute("""select workflow, count(*) as runs, coalesce(round(avg(extract(epoch from finished_at - started_at)))::int, 0) as secs
        from workflow_runs where finished_at is not null group by workflow order by workflow""").fetchall()
    size = scalar(conn, "select pg_size_pretty(pg_database_size(current_database()))")
    return "\n".join(
        [
            "| Komut | Koşu | Ortalama süre (sn) |",
            "|---|---:|---:|",
            *(f"| {r['workflow']} | {r['runs']} | {r['secs']} |" for r in rows),
            "",
            f"Veritabanı boyutu: {size}.",
        ]
    )


def target_sources(conn: Conn) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The state of every registered company without its name or an address, and totals. Fit for a public log."""
    keep = ("id", "priority", "access", "reason", "adapter", "systems", "listed", "opened", "unparsed", "jobs", "fit",
            "applicable", "by_api", "by_browser", "by_hand")  # fmt: skip
    companies = scalar(conn, "select aky.panel_companies(null)")
    rows = [{k: c.get(k) for k in keep} for c in sorted(companies, key=lambda c: c["id"])]
    latest = """(select distinct on (s.job_id) s.job_id, s.total_score, s.rejection_reasons, s.flags from job_scores s
                 order by s.job_id, s.evaluated_at desc, s.id desc) sc"""

    def pairs(sql: str) -> dict[str, int]:
        return {str(r["k"]): r["n"] for r in conn.execute(sql).fetchall()}

    top = conn.execute(
        f"""select coalesce(src.catalog_id, src.id) as ref, sc.total_score as score, j.status, j.channel
            from job_postings j join sources src on src.id = j.source_id join {latest} on sc.job_id = j.id
            where j.duplicate_of is null and j.status in ('SHORTLISTED','REVIEW_REQUIRED') order by sc.total_score desc, j.id limit 15"""  # noqa: S608
    ).fetchall()
    totals = {
        "status": pairs("select status as k, count(*) as n from job_postings group by 1"),
        "channel_of_candidates": pairs(
            """select coalesce(channel, 'NONE') || '/' || coalesce(channel_reason, '') as k, count(*) as n from job_postings
               where status in ('SHORTLISTED','REVIEW_REQUIRED') and duplicate_of is null group by 1"""
        ),
        "rejections": pairs(
            f"select r as k, count(*) as n from {latest}, unnest(sc.rejection_reasons) r group by 1"  # noqa: S608
        ),
        "sources": pairs("select type || '/' || health as k, count(*) as n from sources where permitted group by 1"),
        "inbox": pairs("select classification as k, count(*) as n from inbox_events group by 1"),
        "mail_and_manual": pairs(
            """select j.source_id || '/' || j.status || '/' || to_char(j.first_seen_at, 'MM-DD') as k, count(*) as n
               from job_postings j join sources s on s.id = j.source_id where s.type in ('inbox','manual') group by 1"""
        ),
        "candidate_places": pairs(
            """select coalesce(s.catalog_id, s.id) || '/' || case when trim(j.location) = '' then 'no-place'
                 when j.location ~* 'stanbul' then 'istanbul' when j.location ~* 'turk|türk|, tr$' then 'turkey' else 'elsewhere' end as k,
                 count(*) as n from job_postings j join sources s on s.id = j.source_id
               where j.status in ('SHORTLISTED','REVIEW_REQUIRED') and j.duplicate_of is null group by 1"""
        ),
        "candidate_flags": pairs(
            f"""select f as k, count(*) as n from {latest} join job_postings j on j.id = sc.job_id, unnest(sc.flags) f
                where j.status in ('SHORTLISTED','REVIEW_REQUIRED') and j.duplicate_of is null group by 1"""  # noqa: S608
        ),
        "top": [dict(r) for r in top],
    }
    return rows, totals


def register_sources(conn: Conn) -> list[dict[str, Any]]:
    """What the last scan of each source of the register gave. Their ids hold register numbers only, so an empty list,
    a list without a fitting title and a failed scan can be told apart in a public log. Sources of the yaml carry names
    and stay out."""
    from .sources import classify_source_outcome

    def outcome(r: dict[str, Any]) -> str:
        access = ("OK" if r["listed"] else "NO_JOBS") if r["health"] == "OK" else "UNREAD"
        return classify_source_outcome(access, r["code"] or "")

    return [
        dict(r) | {"outcome": outcome(r)}
        for r in conn.execute(
            """select s.id, s.health, s.last_error_code as code, s.listed, s.opened, s.unparsed, count(j.id) as jobs
               from sources s left join job_postings j on j.source_id = s.id
               where s.origin = 'REGISTER' and s.permitted group by s.id order by s.id"""
        ).fetchall()
    ]
