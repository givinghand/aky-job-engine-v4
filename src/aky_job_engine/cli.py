from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import database as db
from .log import error_code, log
from .settings import Settings
from .state.engine import NotActive


def take_slot(conn: db.Conn, name: str) -> datetime | None:
    """The schedule slot this run works for. Raises SlotTaken when another run has it. A run started by hand has none."""
    given = os.environ.get("AKY_SLOT", "").strip()
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    if given:
        slot, origin = datetime.fromisoformat(given.replace("Z", "+00:00")), "SUPABASE"
    elif os.environ.get("GITHUB_EVENT_NAME") == "schedule":
        slot, origin = db.scalar(conn, "select latest_slot(%s)", (name,)), "GITHUB"
        if slot is None:
            return None
    else:
        return None
    taken = db.scalar(conn, "select slot_start(%s, %s, %s, %s)", (name, slot, run_id, origin))
    conn.commit()
    if not taken:
        raise SlotTaken
    return slot


class SlotTaken(Exception):
    pass


@contextmanager
def tracked(conn: db.Conn, name: str, s: Settings) -> Iterator[dict[str, Any]]:
    slot = take_slot(conn, name)
    counts: dict[str, Any] = {}
    run_id = os.environ.get("GITHUB_RUN_ID") or f"local-{uuid.uuid4().hex[:12]}"
    attempt = int(os.environ.get("GITHUB_RUN_ATTEMPT") or 1)
    row = db.one(
        conn,
        """insert into workflow_runs (github_run_id, attempt, workflow, dry_run) values (%s,%s,%s,%s)
        on conflict (github_run_id, attempt, workflow) do update set started_at = now(), exit_status = 'RUNNING' returning id""",
        (run_id, attempt, name, s.dry_run),
    )
    conn.commit()
    status = "OK"
    try:
        yield counts
    except Exception as exc:
        conn.rollback()
        status = error_code(exc)
        raise
    finally:
        conn.execute(
            "update workflow_runs set finished_at = now(), counts = %s, exit_status = %s where id = %s",
            (json.dumps(counts), status, row["id"]),
        )
        if slot:
            conn.execute(
                "select slot_finish(%s, %s, %s, %s)",
                (name, slot, os.environ.get("GITHUB_RUN_ID", ""), None if status == "OK" else status),
            )
        conn.commit()


def _work(conn: db.Conn, s: Settings, a: argparse.Namespace) -> dict[str, Any]:
    """What each motor does in one run. The browser motor works in Antigravity and asks the bridge, so it is not here."""
    from .adapters.storage import storage
    from .pipelines import (
        assisted,
        classify,
        cleanup,
        discover,
        fulltext,
        intake,
        outreach,
        report,
        source_import,
        submit,
        tailor,
    )

    def collect(boards: bool, most: int) -> dict[str, Any]:
        out: dict[str, Any] = discover.run(
            conn, getattr(a, "source", "all"), most, getattr(a, "force", False), boards=boards
        )
        if out["sources_failed"] and not out["sources_ok"]:
            raise RuntimeError("ALL_SOURCES_FAILED")
        return out

    def make_cvs(most: int) -> dict[str, Any]:
        out = tailor.run(conn, s, most)
        if out["errors"] and not out["cv_built"]:
            raise RuntimeError("TAILORING_FAILED")
        return out

    def read_mail(_: int) -> dict[str, Any]:
        from .adapters.gmail import Gmail, configured, mailer
        from .pipelines import daily, inbox, manual

        if not s.dry_run and not configured():
            return {"skipped": "GMAIL_NOT_CONFIGURED"}
        # The owner's daily intake is read in every mode: it only reads the account's own sent mail.
        intake_mail = daily.read(conn, Gmail()) if configured() else None
        alerts = inbox.read_alerts(conn, Gmail()) if s.dry_run and configured() else {}
        out: dict[str, Any] = inbox.run(conn, s, mailer(s)) | alerts
        # Mail sent after an assisted application is real even while other steps simulate: its answers are read too.
        if s.dry_run and configured() and os.environ.get("AKY_ASSISTED") == "true" and assisted.has_real_mail(conn):
            real = replace(s, dry_run=False)
            out["assisted"] = inbox.run(conn, real, mailer(real))
            out["assisted_todoist"] = manual.sync(conn, real)
        if intake_mail is not None:
            out["daily_intake"] = intake_mail
        return out

    def write_mail(_: int) -> dict[str, Any]:
        from .adapters.gmail import configured, mailer

        if os.environ.get("AKY_ASSISTED") == "true":  # only the drafts and the mail after a confirmed application
            return {"prepare": assisted.prepare(conn, s), "send": assisted.send(conn, s)}
        if not s.dry_run and not configured():
            return {"skipped": "GMAIL_NOT_CONFIGURED"}
        return {
            "followups": outreach.plan_followups(conn, s),
            "prepare": outreach.prepare(conn, s),
            "send": outreach.send(conn, s, mailer(s)),
        }

    def tidy(most: int) -> dict[str, Any]:
        from .adapters.gmail import Gmail, configured

        return cleanup.run(conn, s, storage(s), most, Gmail() if configured() else None)

    return {
        "discovery": lambda n: collect(False, getattr(a, "max_items", None) or n),
        # The research of the sources of the target companies is done outside; its verified file is read here.
        "career_pages": lambda _: {"pages": source_import.run(conn, storage(s)), "boards": collect(True, getattr(a, "max_items", None) or 800)},
        "scoring": lambda _: {"intake": intake.drain(conn), "fulltext": fulltext.run(conn), "score": classify.run(conn)},
        "cv": make_cvs,
        "api_submission": lambda n: submit.submit_ready(conn, s, limit=n),
        "outreach": write_mail,
        "inbox": read_mail,
        "cleanup": tidy,
        "audit": lambda _: {"problems": report.health(conn, s)},
    }  # fmt: skip


def _discover(conn: db.Conn, s: Settings, a: argparse.Namespace) -> dict[str, Any]:
    from .pipelines import registry
    from .state import motors

    registry.load(conn)
    work = _work(conn, s, a)
    return motors.raise_failed({m: motors.run(conn, s, m, work[m]) for m in ("discovery", "career_pages")})


def _process(conn: db.Conn, s: Settings, a: argparse.Namespace) -> dict[str, Any]:
    from .adapters.gmail import Gmail, configured
    from .adapters.storage import storage
    from .pipelines import channels, datacheck, digest, enrich, facts, manual, packs, readiness, reconcile, submit
    from .state import motors

    work = _work(conn, s, a)
    mail = Gmail() if configured() else None
    out: dict[str, Any] = {"reconcile": reconcile.run(conn, s, mail), "answers": channels.sync_answers(conn)}
    out["live_readiness"] = readiness.record(conn, s, ("api_submission", "browser"))
    for m in ("scoring", "cv"):
        out[m] = motors.run(conn, s, m, work[m])
    out["cv_recovery"] = packs.recover(conn, s, storage(s))
    out["letters"] = enrich.run(conn, s, storage(s))
    if os.environ.get("AKY_ASSISTED") == "true" and out["cv"].get(
        "cv_built"
    ):  # company research and drafts follow at once
        conn.execute("select request_run('outreach')")
        conn.commit()
    # A run builds a limited number of CVs; while more wait, one more run is asked for.
    if (
        out["cv"].get("cv_built")
        and conn.execute(
            "select 1 from work_queue where work_type = 'tailor' and state = 'PENDING' and run_after <= now() limit 1"
        ).fetchone()
    ) or (out["letters"]["letters"] and out["letters"]["letters_waiting"]):
        conn.execute("select request_run('process')")
        conn.commit()
    out["hand_out"] = submit.hand_out(conn, s)
    out["api_submission"] = motors.run(conn, s, "api_submission", work["api_submission"])
    out["facts"] = facts.run(conn)
    out["application_page"] = enrich.numbers(conn)
    # once the data was cleaned, whatever a simulated run left behind goes out again at the end of the next run
    out["kept_clean"] = datacheck.keep_clean(conn, storage(s))
    if mail is not None:
        out["digest"] = digest.run(conn, s, mail, storage(s))
    out["todoist"] = manual.sync(conn, s)
    out["cleanup"] = motors.run(conn, s, "cleanup", work["cleanup"])
    return motors.raise_failed(out)


def _motor(conn: db.Conn, s: Settings, a: argparse.Namespace) -> dict[str, Any]:
    """One motor: its switch, its limit, or one run of it alone."""
    from .state import motors

    if a.action == "status":
        return motors.status(conn)
    if a.name not in motors.MOTORS:
        raise ValueError("UNKNOWN_MOTOR")
    if a.action == "run":
        work = _work(conn, s, a)
        if a.name not in work:
            raise ValueError("THIS_MOTOR_RUNS_IN_ANTIGRAVITY")
        return motors.raise_failed({a.name: motors.run(conn, s, a.name, work[a.name])})
    if a.action == "limit" and a.limit is None:
        raise ValueError("LIMIT_MISSING")
    motors.switch(
        conn, a.name, {"on": "ON", "off": "OFF"}.get(a.action), a.limit if a.action == "limit" else None, a.by
    )
    return next({"motor": r} for r in motors.status(conn)["motors"] if r["motor"] == a.name)


def _cv(conn: db.Conn, s: Settings, a: argparse.Namespace) -> dict[str, Any]:
    """The life of the generated CV files. Prints counts and codes only."""
    from .adapters.storage import storage
    from .pipelines import cleanup, packs

    if a.action == "status":
        return cleanup.status(conn)
    if a.action == "check":
        return {"can_be_made_again": packs.check(conn, s, storage(s))}
    if a.action == "storage-test":
        return {"storage": cleanup.storage_test(storage(s))}
    if a.job is None:
        raise ValueError("JOB_MISSING")
    if a.action in ("hold", "release"):
        return {"packs": packs.hold(conn, a.job, a.action == "hold", a.by)}
    if a.action == "archive-again":  # after a failed copy, once its reason is gone
        n = conn.execute(
            """update cv_archives set state = 'SENDING', attempts = 0, code = '' where state = 'FAILED'
               and application_id in (select id from applications where job_id = %s)""",
            (a.job,),
        ).rowcount
        return {"archives": n}
    row = conn.execute(
        "select id from cv_variants where job_id = %s order by version desc limit 1", (a.job,)
    ).fetchone()
    if row is None:
        raise LookupError("NO_CV_FOR_THIS_JOB")
    return {"restore": packs.restore(conn, s, storage(s), row["id"])}


def _outreach(conn: db.Conn, s: Settings, a: argparse.Namespace) -> dict[str, Any]:
    from .adapters.gmail import configured, mailer
    from .pipelines import manual, readiness, reconcile
    from .state import motors

    mail = mailer(s) if s.dry_run or configured() else None
    out: dict[str, Any] = {"reconcile": reconcile.run(conn, s, mail)}
    out["live_readiness"] = readiness.record(conn, s, ("outreach",))
    out["outreach"] = motors.run(conn, s, "outreach", _work(conn, s, a)["outreach"])
    out["todoist"] = manual.sync(conn, s)
    return motors.raise_failed(out)


def _reconcile(conn: db.Conn, s: Settings, a: argparse.Namespace) -> dict[str, Any]:
    from .adapters.gmail import configured, mailer
    from .adapters.todoist import tasks
    from .pipelines import reconcile

    mail = mailer(s) if s.dry_run or configured() else None
    return reconcile.run(conn, s, mail, tasks(s) if s.dry_run or s.todoist_token else None)


def _gmail_check(conn: db.Conn, s: Settings, a: argparse.Namespace) -> dict[str, Any]:
    """Counts only: can the account's own sent mail and its attached files be read."""
    from .adapters.gmail import Gmail

    return {"own_mail_attachments_readable": Gmail().newest_with_attachment()}


def _document_audit(conn: db.Conn, s: Settings, a: argparse.Namespace) -> dict[str, Any]:
    from .adapters.storage import storage
    from .pipelines import integrity

    return integrity.run(conn, s, storage(s))


def _inbox(conn: db.Conn, s: Settings, a: argparse.Namespace) -> dict[str, Any]:
    from .adapters.gmail import Gmail, configured
    from .pipelines import daily, manual
    from .state import motors

    out: dict[str, Any] = {"inbox": motors.run(conn, s, "inbox", _work(conn, s, a)["inbox"])}
    # What the daily intake brought is prepared in this same run, without waiting for the next long one.
    if conn.execute("select 1 from intake_inbox where processed_at is null limit 1").fetchone():
        out["preparation"] = _process(conn, s, a)
        if os.environ.get("AKY_ASSISTED") == "true":
            out["drafts"] = _outreach(conn, s, a)
    else:
        out["todoist"] = manual.sync(conn, s)
    out["daily_list"] = daily.summary(conn)
    if configured():
        out["daily_notice"] = daily.notify(conn, s, Gmail())
    return motors.raise_failed(out)


def _live_readiness(conn: db.Conn, s: Settings, a: argparse.Namespace) -> dict[str, Any]:
    """Codes only. Changes no switch."""
    from .pipelines import channels, readiness

    channels.sync_answers(conn)
    return {"dry_run": s.dry_run, "missing": readiness.record(conn, s)}


def _safeguards_check(conn: db.Conn, s: Settings, a: argparse.Namespace) -> dict[str, Any]:
    from .pipelines import safeguards_check

    out = safeguards_check.run(conn)
    if out["failed"]:
        print(json.dumps(out))
        raise RuntimeError("SAFEGUARDS_CHECK_FAILED")
    return out


def _alert_shapes(conn: db.Conn, s: Settings, a: argparse.Namespace) -> dict[str, Any]:
    from .adapters.gmail import Gmail
    from .pipelines import inbox

    lines = inbox.shapes(Gmail())
    for line in lines:  # built to be safe in a public log: platform hosts, patterns and counts only
        print(line, file=sys.stderr)
    return _to_owner(s, "Uyarı e-postalarının yapısı", lines)


def _survey(conn: db.Conn, s: Settings, a: argparse.Namespace) -> dict[str, Any]:
    from .pipelines import survey

    records, lines = survey.run(a.limit or 200)
    for record in records:  # register number, codes and counts only
        print("source " + json.dumps(record), file=sys.stderr)
    _to_owner(s, "Hedef şirket kaynak taraması", lines)
    count = lambda k: sum(r.get(k, 0) for r in records)  # noqa: E731
    return {"companies": len(records), "ok": sum(r["access"] == "OK" for r in records)} | {
        k: count(k) for k in ("listed", "read", "fit", "review", "out")
    }


def _source_import(conn: db.Conn, s: Settings, a: argparse.Namespace) -> dict[str, Any]:
    from .adapters.storage import storage
    from .pipelines import registry, source_import

    registry.load(conn)
    return source_import.run(conn, storage(s))


def _source_key(conn: db.Conn, s: Settings, a: argparse.Namespace) -> dict[str, Any]:
    from .adapters.storage import storage
    from .pipelines import source_delivery

    return {"public_key": source_delivery.new_key(storage(s))}


def _operations(conn: db.Conn, s: Settings, a: argparse.Namespace) -> dict[str, Any]:
    from .pipelines import operations

    return operations.status(conn)


def _answers_upload(conn: db.Conn, s: Settings, a: argparse.Namespace) -> dict[str, Any]:
    from .adapters.storage import storage
    from .pipelines import source_delivery

    sealed = Path(a.path).read_text(encoding="utf-8")
    return source_delivery.receive_answers(conn, storage(s), sealed)


def _letter_upload(conn: db.Conn, s: Settings, a: argparse.Namespace) -> dict[str, Any]:
    from .adapters.storage import storage
    from .pipelines import source_delivery

    return source_delivery.receive_letter_tr(storage(s), Path(a.path).read_text(encoding="utf-8"))


def _source_upload(conn: db.Conn, s: Settings, a: argparse.Namespace) -> dict[str, Any]:
    from .adapters.storage import storage
    from .pipelines import source_delivery

    n = source_delivery.receive(storage(s), Path(a.path).read_text(encoding="utf-8"))
    return {"stored_companies": n} | _source_import(conn, s, a)


def _source_report(conn: db.Conn, s: Settings, a: argparse.Namespace) -> dict[str, Any]:
    from .pipelines import report

    rows, totals = report.target_sources(conn)
    for row in rows:  # register number, codes and counts only
        print("company " + json.dumps(row), file=sys.stderr)
    for row in report.register_sources(conn):
        print("source " + json.dumps(row), file=sys.stderr)
    return totals


def _report(conn: db.Conn, s: Settings, a: argparse.Namespace) -> None:
    from .pipelines import report

    if _in_public_log():  # which postings fit the candidate, and what became of them, stays out of it
        text = f"## AKY Job Engine\n\n### Kaynaklar\n\n{report.by_source(conn, fit=False)}\n\n### Süre ve maliyet\n\n{report.cost(conn)}\n"
    else:
        text = f"## AKY Job Engine\n\n{report.markdown(conn)}\n\n### Kaynaklar\n\n{report.by_source(conn)}\n\n### Türkiye ilanları\n\n{report.home(conn)}\n\n### En uygun ilanlar\n\n{report.shortlist(conn)}\n\n### Karar bekleyen ilanlar\n\n{report.shortlist(conn, status='REVIEW_REQUIRED')}\n\n### Süre ve maliyet\n\n{report.cost(conn)}\n"
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(text)
    print(text)


def _watchdog(conn: db.Conn, s: Settings, a: argparse.Namespace) -> dict[str, Any]:
    from .state import motors

    seen = motors.raise_failed({"audit": motors.run(conn, s, "audit", _work(conn, s, a)["audit"])})["audit"]
    if "skipped" in seen:
        return seen
    problems = seen["problems"]
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    line = "## Watchdog\n\n" + ("\n".join(f"- {p}" for p in problems) or "Sorun yok.") + "\n"
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(line)
    print(line)
    critical = {
        "ALL_SOURCES_FAILING",
        "WORK_DEAD",
        "SIDE_EFFECT_UNCERTAIN",
        "DB_OVER_85_PERCENT",
        "RECEIPT_WAITING_4H",
        "DISCOVER_STALE",
    } & set(problems)
    if critical:  # a red run is what makes GitHub e-mail the owner
        raise RuntimeError("WATCHDOG_CRITICAL")
    return {"problems": problems}


def _backup(conn: db.Conn, s: Settings, a: argparse.Namespace) -> dict[str, Any]:
    from .pipelines import backup

    raw = backup.seal(backup.dump(conn))
    path = Path(a.path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    return {"bytes": len(raw)}


def _restore(conn: db.Conn, s: Settings, a: argparse.Namespace) -> dict[str, Any]:
    from .pipelines import backup

    return {"rows": sum(backup.restore(conn, backup.unseal(Path(a.path).read_bytes())).values())}


def _store_backup(conn: db.Conn, s: Settings, a: argparse.Namespace) -> dict[str, Any]:
    """Into the private bucket: files of a run in a public repository can be downloaded by anyone."""
    from .adapters.storage import SupabaseStorage, storage

    store = storage(s)
    if not isinstance(store, SupabaseStorage):
        raise RuntimeError("STORAGE_NOT_CONFIGURED")
    store.put(
        f"backups/aky-{datetime.now(UTC):%Y%m%dT%H%M%SZ}.enc", Path(a.path).read_bytes(), "application/octet-stream"
    )
    return {"stored": True}


def _data_check(conn: db.Conn, s: Settings, a: argparse.Namespace) -> dict[str, Any]:
    from .adapters.storage import storage
    from .pipelines import datacheck

    if a.command == "link-check":
        return datacheck.check_links(conn)
    store = storage(s)
    return datacheck.clean(conn, store) if a.command == "data-clean" else datacheck.report(conn, store)


def _sealed_sample(conn: db.Conn, s: Settings, a: argparse.Namespace) -> dict[str, Any]:
    from .pipelines import datacheck

    sealed = datacheck.sealed_sample(conn, Path(a.path).read_text().strip())
    for i in range(0, len(sealed), 4000):  # encrypted; in pieces, because a log line has a limit
        print(f"SEALED {i // 4000:04d} {sealed[i : i + 4000]}")
    return {"characters": len(sealed)}


def _scope(conn: db.Conn, s: Settings, a: argparse.Namespace) -> dict[str, Any]:
    from .settings import config

    families, regions = set(config("search_profiles")["families"]), set(config("search_profiles")["regions"])
    if (
        a.confirm != "I APPROVE LIVE SENDING"
        or not set(a.families) <= families
        or not set(a.countries) <= regions
        or not 1 <= a.days <= 90
    ):
        raise ValueError("SCOPE_NOT_CONFIRMED")
    row = db.one(
        conn,
        """insert into approved_scope (kind, role_families, countries, companies, max_per_day, approved_by, note, expires_at)
        values (%s,%s,%s,%s,%s,%s,%s, now() + make_interval(days => %s)) returning id""",
        (a.kind, a.families, a.countries, a.companies or [], a.max_per_day, a.by, a.note, a.days),
    )
    db.audit(conn, "approved_scope", row["id"], "SCOPE_APPROVED", {"kind": a.kind, "max_per_day": a.max_per_day}, a.by)
    return {"scope_id": row["id"]}


def _switch(state: str) -> Any:
    def go(conn: db.Conn, s: Settings, a: argparse.Namespace) -> dict[str, Any]:
        conn.execute(
            "update automation_state set global_state = %s, updated_by = %s, updated_at = now()", (state, a.by)
        )
        if state == "STOPPED":
            conn.execute("update approved_scope set revoked_at = now() where revoked_at is null")
        db.audit(conn, "automation_state", "global", state, actor=a.by)
        return {"state": state}

    return go


def _receipt(conn: db.Conn, s: Settings, a: argparse.Namespace) -> dict[str, Any]:
    from .pipelines.submit import record_receipt

    record_receipt(conn, a.application, a.receipt_id, a.kind, a.by)
    return {"confirmed": a.application}


def _not_submitted(conn: db.Conn, s: Settings, a: argparse.Namespace) -> dict[str, Any]:
    from .pipelines.submit import not_submitted

    not_submitted(conn, a.application, a.by)
    return {"open_again": a.application}


def retry_refused(conn: db.Conn) -> None:
    """After the owner repairs the token, slots GitHub refused get another try. Older ones stay too late."""
    conn.execute(
        """update schedule_slots set state = 'RETRY', attempts = 0, run_after = now(), finished_at = null
           where state = 'FAILED' and last_error like 'GITHUB\\_%' and slot > now() - interval '4 hours'"""
    )


def _scheduler(conn: db.Conn, s: Settings, a: argparse.Namespace) -> dict[str, Any]:
    """Supabase Cron on, off or its last slots. It can only start DRY_RUN runs of the repository given here."""
    if a.action == "on":
        role = db.scalar(conn, "select role from engines where repository = %s", (a.repository,))
        if role not in (None, "ACTIVE"):  # two schedules for one database is what `engine switch` prevents
            raise RuntimeError("NOT_THE_ACTIVE_ENGINE")
        db.scalar(conn, "select scheduler_on(%s)", (a.repository,))
        retry_refused(conn)
    elif a.action == "off":
        db.scalar(conn, "select scheduler_off()")
    conn.commit()
    state = db.one(conn, "select scheduler_enabled, scheduler_seen_at::text from automation_state")
    slots = conn.execute(
        """select workflow, slot::text, state, origin, attempts, github_run_id, last_error from schedule_slots
           order by slot desc, workflow limit 12"""
    ).fetchall()
    return state | {"slots": slots}


def _bridge_check(conn: db.Conn, s: Settings, a: argparse.Namespace) -> dict[str, Any]:
    """Is the Edge Function up, open to its own tokens and connected to the database? Asks with a token that cannot exist."""
    from .adapters.bridge import find

    return {"bridge": find(s.supabase_url)}


def _bridge_test(conn: db.Conn, s: Settings, a: argparse.Namespace) -> dict[str, Any]:
    from .adapters.bridge import address, find
    from .pipelines import bridge_test

    names = [name for name, state in find(s.supabase_url).items() if state == "READY"]
    if not names:
        raise RuntimeError("NO_BRIDGE_ANSWERS")
    if a.command == "bridge-chain-test":
        return {"function": names[0]} | bridge_test.run_chain(conn, address(s.supabase_url, names[0]), s)
    test = {"bridge-auth-test": bridge_test.run_auth, "bridge-batch-test": bridge_test.run_batch}.get(
        a.command, bridge_test.run
    )
    return {"function": names[0]} | test(conn, address(s.supabase_url, names[0]))


def _dashboard(conn: db.Conn, s: Settings, a: argparse.Namespace) -> dict[str, Any]:
    from .adapters.gmail import Gmail
    from .pipelines import dashboard

    if a.action == "revoke":
        return {"dashboard": dashboard.revoke(conn)}
    project = dashboard.Project(s, os.environ.get("SUPABASE_PUBLISHABLE_KEY", "").strip())
    if a.action == "invite":
        return {"dashboard": dashboard.invite(conn, s, project, Gmail(), a.repository)}
    out = dashboard.check(conn, project)
    print(json.dumps({"dashboard": out}))
    if out["failed"]:
        raise RuntimeError("DASHBOARD_CHECK_FAILED")
    return {"checks": sum(v == "PASS" for v in out.values())}


def _counters(conn: db.Conn, s: Settings, a: argparse.Namespace) -> dict[str, Any]:
    from .pipelines import bridge_test

    return bridge_test.counters(conn)


def _engine(conn: db.Conn, s: Settings, a: argparse.Namespace) -> dict[str, Any]:
    """Which repository works on this database. `switch` makes this one active and archives the other in one step."""
    if a.action == "switch":
        if a.confirm != "MAKE THIS REPOSITORY ACTIVE":
            raise ValueError("SWITCH_NOT_CONFIRMED")
        db.scalar(conn, "select engine_switch(%s)", (a.repository,))
        conn.commit()
    rows = conn.execute("select repository, role, since::text from engines order by role, repository").fetchall()
    return {"engines": rows, "scheduler": db.scalar(conn, "select scheduler_repository from automation_state")}


def _upload_profile(conn: db.Conn, s: Settings, a: argparse.Namespace) -> dict[str, Any]:
    from .adapters.storage import storage
    from .pipelines import profile

    return profile.upload(storage(s), Path(a.folder))


def _check_profile(conn: db.Conn, s: Settings, a: argparse.Namespace) -> dict[str, Any]:
    from .adapters.storage import storage
    from .pipelines import profile

    return profile.check(s, storage(s))


def _registry(conn: db.Conn, s: Settings, a: argparse.Namespace) -> dict[str, Any]:
    from .pipelines import registry

    return registry.load(conn)


def _bridge_mode(conn: db.Conn, s: Settings, a: argparse.Namespace) -> dict[str, Any]:
    """LIVE lets the local agent record real applications. It sends nothing and lifts no other gate."""
    if a.mode == "LIVE" and a.confirm != "I APPROVE LIVE RECORDS":
        raise ValueError("LIVE_NOT_CONFIRMED")
    conn.execute("update automation_state set bridge_mode = %s, updated_by = %s, updated_at = now()", (a.mode, a.by))
    db.audit(conn, "automation_state", "bridge", f"BRIDGE_{a.mode}", actor=a.by)
    return {"bridge_mode": a.mode}


def _override(conn: db.Conn, s: Settings, a: argparse.Namespace) -> dict[str, Any]:
    from .pipelines.classify import override

    override(conn, a.job, a.status, a.by, a.reason)
    return {"job": a.job, "status": a.status}


def _add_posting(conn: db.Conn, s: Settings, a: argparse.Namespace) -> dict[str, Any]:
    from .pipelines import intake

    text = os.environ.get("POSTING_TEXT", "") or (Path(a.text_file).read_text(encoding="utf-8") if a.text_file else "")
    job = intake.add(conn, a.title, a.company, a.url, a.location, text, a.by)
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as f:
            f.write(f"job={job}\n")
    return {"job": job}


def _domain(conn: db.Conn, s: Settings, a: argparse.Namespace) -> dict[str, Any]:
    n = conn.execute("update companies set canonical_domain = %s where id = %s", (a.domain.lower(), a.company)).rowcount
    return {"updated": n}


def _in_public_log() -> bool:
    """Logs and summaries of GitHub runs are readable by anyone in a public repository."""
    return os.environ.get("GITHUB_ACTIONS") == "true"


def _to_owner(s: Settings, subject: str, lines: list[str]) -> dict[str, Any]:
    """On a runner the text goes to the owner's own mailbox and only its length to the log. Locally it is printed."""
    if not _in_public_log():
        print("\n".join(lines))
        return {"rows": len(lines)}
    if os.environ.get("OWNER_EMAIL_NOTIFICATIONS_ENABLED", "").strip().lower() == "false":
        return {"rows": len(lines), "mailed": False}
    from .adapters.gmail import Gmail, configured

    if not lines or not configured() or not s.candidate_email:
        return {"rows": len(lines), "mailed": False}
    Gmail().send(s.candidate_email, subject, "\n".join(lines), f"owner:{uuid.uuid4().hex}")
    return {"rows": len(lines), "mailed": True}


def _queue(conn: db.Conn, s: Settings, a: argparse.Namespace) -> dict[str, Any]:
    rows = conn.execute("""select m.id, m.reason, m.priority, m.application_id, m.dry_run, c.legal_name, j.title, m.original_url from manual_actions m
            left join job_postings j on j.id = m.job_id left join companies c on c.id = j.company_id where m.resolved_at is null order by m.dry_run, m.priority, m.id""").fetchall()
    keys = ("id", "reason", "priority", "application_id", "legal_name", "title", "original_url")
    lines = [" | ".join(str(r[k] or "-") for k in keys) + (" | SIMULATION" if r["dry_run"] else "") for r in rows]
    return _to_owner(s, "Sizi bekleyen işler", lines)


def _doctor(conn: db.Conn, s: Settings, a: argparse.Namespace) -> None:
    from .pipelines import doctor

    text = doctor.markdown(doctor.run(conn, s))
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(text)
    print(text)


def _init_storage(conn: db.Conn, s: Settings, a: argparse.Namespace) -> dict[str, Any]:
    from .adapters.storage import SupabaseStorage

    SupabaseStorage(s).ensure_private_bucket()
    return {"bucket": "private"}


def _files(conn: db.Conn, s: Settings, a: argparse.Namespace) -> dict[str, Any]:
    from .adapters.storage import storage

    store, out, n = storage(s), Path(a.out), 0
    for v in conn.execute(
        "select job_id, storage_keys from cv_variants where passed and (%s::bigint is null or job_id = %s) order by id",
        (a.job, a.job),
    ).fetchall():
        for key in v["storage_keys"].values():
            path = out / f"job-{v['job_id']}" / key.rsplit("/", 1)[-1]
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(store.get(key))
            n += 1
    return {"files": n}


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="aky_job_engine.cli")
    sub = p.add_subparsers(dest="command", required=True)

    def cmd(name: str, fn: Any, *, track: bool = False) -> argparse.ArgumentParser:
        c = sub.add_parser(name)
        c.set_defaults(fn=fn, track=track)
        return c

    sub.add_parser("migrate").set_defaults(fn=None, track=False)
    sub.add_parser("check-database").set_defaults(fn=None, track=False)
    c = cmd("discover", _discover, track=True)
    c.add_argument("--source", default="all")
    c.add_argument(
        "--max-items", type=int, help="new postings per run instead of the limit of the motor; the rest waits"
    )
    c.add_argument("--force", action="store_true", help="ignore polling intervals")
    cmd("process", _process, track=True)
    cmd("outreach", _outreach, track=True)
    cmd("inbox", _inbox, track=True)
    cmd("gmail-check", _gmail_check)
    cmd("reconcile", _reconcile, track=True)
    cmd("watchdog", _watchdog, track=True)
    cmd("report", _report)
    cmd("queue", _queue)
    cmd("doctor", _doctor)
    cmd("init-storage", _init_storage)
    cmd("alert-shapes", _alert_shapes)
    cmd("source-report", _source_report)
    cmd("source-import", _source_import)
    cmd("document-audit", _document_audit)
    cmd("source-key", _source_key)
    cmd("source-upload", _source_upload).add_argument("path")
    cmd("answers-upload", _answers_upload).add_argument("path")
    cmd("letter-upload", _letter_upload).add_argument("path")
    cmd("operations", _operations)
    cmd("survey", _survey).add_argument("--limit", type=int, default=0)
    c = cmd("export-files", _files)
    c.add_argument("--out", required=True)
    c.add_argument("--job", type=int)
    cmd("backup", _backup, track=True).add_argument("path")
    cmd("restore", _restore).add_argument("path")
    cmd("store-backup", _store_backup).add_argument("path")
    actor = os.environ.get("GITHUB_ACTOR") or os.environ.get("USER") or "local"
    c = cmd("motor", _motor)
    c.add_argument("action", choices=["status", "on", "off", "limit", "run"])
    c.add_argument("name", nargs="?", default="")
    c.add_argument("--limit", type=int, help="most items per run; 0 goes back to the default")
    c.add_argument("--by", default=actor)
    c = cmd("cv", _cv)
    c.add_argument("action", choices=["status", "check", "storage-test", "restore", "hold", "release", "archive-again"])
    c.add_argument("--job", type=int)
    c.add_argument("--by", default=actor)
    c = cmd("receipt", _receipt)
    c.add_argument("--application", type=int, required=True)
    c.add_argument("--receipt-id", required=True)
    c.add_argument("--kind", choices=["PORTAL_ID", "PORTAL_EMAIL", "USER_CONFIRMED"], default="PORTAL_ID")
    c.add_argument("--by", default=actor)
    c = cmd("not-submitted", _not_submitted)
    c.add_argument("--application", type=int, required=True)
    c.add_argument("--by", default=actor)
    cmd("import-registry", _registry)
    c = cmd("scheduler", _scheduler)
    c.add_argument("action", choices=["on", "off", "status"])
    c.add_argument("--repository", default=os.environ.get("GITHUB_REPOSITORY", ""))
    c = cmd("engine", _engine)
    c.add_argument("action", choices=["status", "switch"])
    c.add_argument("--repository", default=os.environ.get("GITHUB_REPOSITORY", ""))
    c.add_argument("--confirm", default="")
    cmd("upload-profile", _upload_profile).add_argument("folder")
    cmd("check-profile", _check_profile)
    cmd("bridge-check", _bridge_check)
    cmd("bridge-test", _bridge_test)
    cmd("bridge-auth-test", _bridge_test)
    cmd("bridge-batch-test", _bridge_test)
    cmd("bridge-chain-test", _bridge_test)
    cmd("counters", _counters)
    cmd("data-audit", _data_check)
    cmd("data-clean", _data_check)
    cmd("link-check", _data_check)
    cmd("data-sample", _sealed_sample).add_argument("path")
    cmd("live-readiness", _live_readiness)
    cmd("safeguards-check", _safeguards_check)
    c = cmd("dashboard", _dashboard)
    c.add_argument("action", choices=["invite", "revoke", "check"])
    c.add_argument("--repository", default=os.environ.get("GITHUB_REPOSITORY", ""))
    c = cmd("bridge-mode", _bridge_mode)
    c.add_argument("mode", choices=["DRY_RUN", "LIVE"])
    c.add_argument("--confirm", default="")
    c.add_argument("--by", default=actor)
    c = cmd("override", _override)
    c.add_argument("--job", type=int, required=True)
    c.add_argument("--status", required=True)
    c.add_argument("--reason", required=True)
    c.add_argument("--by", default=actor)
    c = cmd("add-posting", _add_posting)
    c.add_argument("--title", required=True)
    c.add_argument("--company", required=True)
    c.add_argument("--url", required=True)
    c.add_argument("--location", default="Istanbul, Türkiye")
    c.add_argument("--text-file", help="the posting text; POSTING_TEXT in the environment does the same")
    c.add_argument("--by", default=actor)
    c = cmd("set-domain", _domain)
    c.add_argument("--company", type=int, required=True)
    c.add_argument("--domain", required=True)
    c = cmd("approve-scope", _scope)
    c.add_argument("--kind", choices=["application", "outreach"], required=True)
    c.add_argument("--families", nargs="+", required=True)
    c.add_argument("--countries", nargs="+", required=True)
    c.add_argument("--companies", nargs="*")
    c.add_argument("--max-per-day", type=int, default=1)
    c.add_argument("--days", type=int, default=14)
    c.add_argument("--note", required=True)
    c.add_argument("--confirm", required=True)
    c.add_argument("--by", default=actor)
    return p


# Read-only, or work on another database (the restore drill): neither the work lock nor the active-engine rule applies.
UNGUARDED = {
    "operations",
    "report",
    "survey",
    "source-report",
    "motor-status",
    "doctor",
    "bridge-check",
    "counters",
    "check-profile",
    "restore",
}
# Commands that never look at the candidate's texts, so they run without fetching the private profile.
NO_PROFILE = {"motor-status", "backup", "restore", "store-backup", "report", "watchdog", "scheduler", "engine", "bridge-check", "bridge-mode", "bridge-test", "bridge-auth-test", "bridge-batch-test", "counters", "dashboard", "safeguards-check",
              "init-storage", "upload-profile", "stop", "resume", "receipt", "not-submitted", "set-domain", "operations", "answers-upload"}  # fmt: skip


def prepare(conn: db.Conn, s: Settings, command: str) -> None:
    from .pipelines import profile
    from .state import engine

    if command not in UNGUARDED:
        engine.enter(conn, s)
    if command not in NO_PROFILE:
        profile.activate(s)


def main(argv: list[str] | None = None) -> int:
    a = parser().parse_args(argv)
    try:
        s = Settings()
        if a.command == "migrate":
            print(json.dumps({"applied": db.migrate(s)}))
            return 0
        if a.command == "check-database":
            print(json.dumps({"hosted_database": db.reachable(s), "state": "WAITING_FOR_OWNER_APPROVAL"}))
            return 0
        with db.connect(s) as conn:
            from .pipelines import operations

            if operations.enabled():
                s = operations.apply(conn, s)
            switching = a.command == "motor" and a.action != "run"  # a switch must also work while a run is under way
            prepare(conn, s, "motor-status" if switching else a.command)
            if a.track:
                with tracked(conn, a.command, s) as counts:
                    counts |= a.fn(conn, s, a) or {}
                    print(json.dumps({"command": a.command, "dry_run": s.dry_run, "result": counts}))
            else:
                out = a.fn(conn, s, a)
                if out is not None:
                    print(json.dumps(out))
        return 0
    except NotActive:
        print(json.dumps({"command": a.command, "skipped": "NOT_THE_ACTIVE_ENGINE"}))
        return 0
    except SlotTaken:
        print(json.dumps({"command": a.command, "skipped": "SLOT_TAKEN"}))
        return 0
    except Exception as exc:  # no traceback: it can print rows, addresses or connection strings
        if os.environ.get("AKY_DEBUG") == "1" and not os.environ.get("CI"):
            raise
        log(a.command, "failed", error_code=error_code(exc))
        return 1


if __name__ == "__main__":
    sys.exit(main())
