"""Unified cross-platform CLI for AKY V4 Cloud and Local operators.

Works identically on Linux (Google-managed Remote Agents, GitHub Actions) and Windows
with Python 3.12+ and zero PowerShell dependency.
"""

from __future__ import annotations

import argparse
import getpass
import json
import signal
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from operators.core import platform
from operators.core.auth import AuthRegistry
from operators.core.batch import BatchOperator
from operators.core.bridge_client import BridgeError, OperatorBridgeClient
from operators.core.channel import apply_on_channel, from_records
from operators.core.config import OperatorConfig, OperatorMode, RuntimeTarget, desktop_defaults
from operators.core.locking import LockAcquisitionError
from operators.core.pdf_upload import generate_synthetic_v18_sized_pdf, prepare_in_memory_pdf
from operators.core.rehearsal import open_driver, rehearse
from operators.core.session import default_session_file
from operators.core.synthetic_portal import SyntheticPortalServer, SyntheticPortalSubmitter
from operators.core.workflow import PortalSubmissionRequest
from operators.local.paths import default_desktop_session_file
from operators.local.runner import LocalExecutor
from operators.local.secret_store import SecretStoreError, default_desktop_secret_store


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="aky-operator",
        description="AKY V4 modular Cloud-First / Local Desktop operator CLI (Bridge Contract 3.0)",
    )
    parser.add_argument(
        "--runtime",
        choices=[RuntimeTarget.CLOUD.value, RuntimeTarget.LOCAL.value],
        default=RuntimeTarget.CLOUD.value,
        help="Execution runtime: cloud (default, stateless Remote Agents) or local (Windows/Desktop workstation)",
    )
    parser.add_argument(
        "--mode",
        choices=[OperatorMode.DRY_RUN.value, OperatorMode.LIVE.value],
        default=None,
        help="Bridge mode (default: AKY_MODE or DRY_RUN)",
    )
    parser.add_argument("--operator-id", default=None, help="Operator identifier matching ^[a-z0-9_-]{2,40}$")
    parser.add_argument("--bridge-url", default=None, help="Bridge base URL (default: AKY_BRIDGE_URL)")
    parser.add_argument("--dotenv", default=None, help="Optional local .env path (local runtime only)")
    parser.add_argument("--lock-dir", default=None, help="Optional local lock directory (local runtime only)")
    parser.add_argument(
        "--browser",
        choices=["auto", "chrome", "edge"],
        default="auto",
        help="Browser channel for local/browser driver (auto, chrome, edge)",
    )
    parser.add_argument(
        "--profile",
        default=None,
        help="Optional persistent local browser profile name or safe path outside repo/OneDrive (local runtime only)",
    )
    parser.add_argument("--allow-loopback", action="store_true", help="Allow http://127.0.0.1 for local tests")

    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("doctor", help="GET /v3/doctor — verify token, schema 3.0, mode, scopes, stop flag")

    q = sub.add_parser("queue", help="GET /v3/queue — list jobs needing work")
    q.add_argument("--limit", type=int, default=10)
    q.add_argument("--cursor", default=None)
    q.add_argument(
        "--status", choices=["NEEDS_JD", "READY_TO_APPLY", "WAITING_USER", "SUBMITTED_UNVERIFIED"], default=None
    )

    sub.add_parser("status", help="GET /v3/status — queue and lease counts only")

    intake = sub.add_parser("intake", help="POST /v3/intake — submit a user-observed posting")
    intake.add_argument("--source", required=True, choices=platform.SOURCES)
    intake.add_argument("--url", required=True)
    intake.add_argument("--title", required=True)
    intake.add_argument("--employer", required=True)
    intake.add_argument("--location", default="")
    intake.add_argument("--full-text", default="")
    intake.add_argument("--requisition-id", default=None)
    intake.add_argument("--observed-at", default=None)
    intake.add_argument("--idempotency-key", default=None)

    claim = sub.add_parser("claim", help="POST /v3/jobs/{id}/claim — acquire 15-minute DB lease")
    claim.add_argument("--job-id", type=int, required=True)
    claim.add_argument("--expected-revision", type=int, required=True)
    claim.add_argument("--idempotency-key", default=None)

    hb = sub.add_parser("heartbeat", help="POST /v3/jobs/{id}/heartbeat — extend lease")
    hb.add_argument("--job-id", type=int, required=True)
    hb.add_argument("--lease-id", required=True)
    hb.add_argument("--fencing-token", type=int, required=True)
    hb.add_argument("--idempotency-key", default=None)

    jd = sub.add_parser("jd", help="POST /v3/jobs/{id}/jd — submit full job description (>= 400 chars)")
    jd.add_argument("--job-id", type=int, required=True)
    jd.add_argument("--lease-id", required=True)
    jd.add_argument("--fencing-token", type=int, required=True)
    jd.add_argument("--expected-revision", type=int, required=True)
    jd.add_argument("--source-url", required=True)
    jd.add_argument("--full-text", required=True)
    jd.add_argument("--observed-at", default=None)
    jd.add_argument("--idempotency-key", default=None)

    pack = sub.add_parser("fetch-pack", help="GET /v3/jobs/{id}/pack — retrieve V18 signed pack metadata")
    pack.add_argument("--job-id", type=int, required=True)
    pack.add_argument("--lease-id", required=True)
    pack.add_argument("--fencing-token", type=int, required=True)
    pack.add_argument("--expected-revision", type=int, required=True)

    res = sub.add_parser("result", help="POST /v3/jobs/{id}/result — record outcome and close lease")
    res.add_argument("--job-id", type=int, required=True)
    res.add_argument("--lease-id", required=True)
    res.add_argument("--fencing-token", type=int, required=True)
    res.add_argument("--expected-revision", type=int, required=True)
    res.add_argument(
        "--outcome", required=True, choices=["SUBMITTED_UNVERIFIED", "APPLIED_CONFIRMED", "WAITING_USER", "CLOSED"]
    )
    res.add_argument("--receipt-id", default=None)
    res.add_argument(
        "--receipt-kind", choices=["PORTAL_ID", "PORTAL_EMAIL", "USER_CONFIRMED", "SIMULATED"], default=None
    )
    res.add_argument("--user-confirmed", action="store_true")
    res.add_argument("--observed-at", default=None)
    res.add_argument("--idempotency-key", default=None)

    rel = sub.add_parser("release", help="POST /v3/jobs/{id}/release — release lease")
    rel.add_argument("--job-id", type=int, required=True)
    rel.add_argument("--lease-id", required=True)
    rel.add_argument("--fencing-token", type=int, required=True)
    rel.add_argument("--reason", required=True, choices=["NOT_STARTED", "STOPPED_BEFORE_SUBMIT", "UNCERTAIN"])
    rel.add_argument("--idempotency-key", default=None)

    auth_cmd = sub.add_parser("auth-check", help="Check platform authentication policy without network access")
    auth_cmd.add_argument("--platform", required=True)
    auth_cmd.add_argument("--url", default="")

    creds = sub.add_parser(
        "credentials", help="Manage Desktop service secret in Windows Credential Manager / DPAPI (no plaintext)"
    )
    creds.add_argument("cred_action", choices=["status", "set", "delete"])

    go = sub.add_parser("go", help="The standard start: works through the batch, or goes on with the open one")
    go.add_argument("--max-jobs", type=int, default=10, help="jobs per batch, 1 to 50")
    go.add_argument("--max-minutes", type=float, default=25.0, help="stops in good order after this time")
    go.add_argument("--driver", choices=["auto", "browser", "form"], default="auto")
    run = sub.add_parser(
        "run", help="The whole operation: intake, documents, delivery, then the permitted applications"
    )
    run.add_argument("--postings", default=None, help="folder of posting files (*.json); outside repo & OneDrive")
    run.add_argument("--out", default=None, help="where the documents go; outside repo & OneDrive")
    run.add_argument("--wait-minutes", type=float, default=15.0, help="how long to wait for the engine")
    run.add_argument("--max-jobs", type=int, default=10)
    run.add_argument("--max-minutes", type=float, default=25.0)
    run.add_argument("--driver", choices=["auto", "browser", "form"], default="auto")

    many = sub.add_parser("intake-batch", help="POST /v3/intake/batch — the postings of a file or folder")
    many.add_argument("--postings", required=True)
    ask = sub.add_parser("request-docs", help="POST /v3/documents/request")
    ask.add_argument("--job-id", type=int, action="append", required=True)
    sub.add_parser("flow", help="GET /v3/flow — state of every handed-in posting")
    get = sub.add_parser("deliver", help="Download and verify the documents of ready jobs")
    get.add_argument("--job-id", type=int, action="append", required=True)
    get.add_argument("--out", default="~/aky-packages")

    one = sub.add_parser("apply-channel", help="One more channel of an opportunity, through the ledger; DRY_RUN")
    one.add_argument("--job-id", type=int, required=True)
    one.add_argument(
        "--channel",
        default=None,
        help="channel of the posting records, e.g. linkedin; needed when more than one is open",
    )
    one.add_argument("--driver", choices=["auto", "browser", "form"], default="auto")
    sub.add_parser("platforms", help="GET /v3/platforms — health of every platform")

    rehearsal = sub.add_parser("rehearsal", help="Ten invented applications on this machine; no bridge, no secret")
    rehearsal.add_argument("--driver", choices=["auto", "browser", "form"], default="auto")

    sub.add_parser("synthetic-selftest", help="Run offline synthetic portal + V18-sized Buffer PDF self-test")
    return parser


def _now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _config_from_args(args: argparse.Namespace) -> OperatorConfig:
    runtime = RuntimeTarget(args.runtime)
    mode = OperatorMode(args.mode) if args.mode else None
    is_local = runtime is RuntimeTarget.LOCAL
    dotenv = Path(args.dotenv) if (args.dotenv and is_local) else None
    lock_dir = Path(args.lock_dir) if (args.lock_dir and is_local) else None
    cfg = OperatorConfig.from_env(
        runtime=runtime,
        mode=mode,
        operator_id=args.operator_id,
        bridge_url=args.bridge_url,
        dotenv_path=dotenv,
        lock_dir=lock_dir,
        allow_insecure_loopback=bool(args.allow_loopback),
        use_desktop_defaults=is_local,
        session_file=None if is_local else default_session_file(),
    )
    if is_local and cfg.session_file is None:
        return OperatorConfig(
            bridge_url=cfg.bridge_url,
            bridge_token=cfg.bridge_token,
            operator_id=cfg.operator_id,
            mode=cfg.mode,
            runtime=cfg.runtime,
            schema_version=cfg.schema_version,
            timeout_seconds=cfg.timeout_seconds,
            max_retries=cfg.max_retries,
            max_retry_wait_seconds=cfg.max_retry_wait_seconds,
            queue_limit=cfg.queue_limit,
            allow_insecure_loopback=cfg.allow_insecure_loopback,
            lock_dir=cfg.lock_dir,
            expected_scopes=cfg.expected_scopes,
            service_secret=cfg.service_secret,
            session_file=default_desktop_session_file(cfg.operator_id),
        )
    return cfg


def _local_executor_from_args(args: argparse.Namespace) -> LocalExecutor:
    mode = OperatorMode(args.mode) if args.mode else None
    dotenv = Path(args.dotenv) if args.dotenv else None
    lock_dir = Path(args.lock_dir) if args.lock_dir else None
    return LocalExecutor.from_env(
        mode=mode,
        operator_id=args.operator_id,
        bridge_url=args.bridge_url,
        dotenv_path=dotenv,
        lock_dir=lock_dir,
        allow_insecure_loopback=bool(args.allow_loopback),
        browser_channel=args.browser,
        browser_profile=args.profile,
    )


def _run_synthetic_selftest() -> dict[str, Any]:
    raw_pdf = generate_synthetic_v18_sized_pdf(target_min_bytes=65_536)
    payload = prepare_in_memory_pdf("synthetic_v18_cv.pdf", raw_pdf)
    with SyntheticPortalServer() as portal:
        session_token = portal.state.create_session()
        submitter = SyntheticPortalSubmitter(portal.base_url, approve_gate=True)
        try:
            resp = submitter.submit(
                PortalSubmissionRequest(
                    job_id=101,
                    application_id=1,
                    platform="synthetic_portal",
                    apply_url=f"{portal.base_url}/api/jobs",
                    mode=OperatorMode.DRY_RUN,
                    cv_pdf=payload,
                    cover_letter_pdf=None,
                    auth_headers={"X-Session-Token": session_token},
                )
            )
        finally:
            submitter.close()
    return {
        "status": "PASS" if resp.outcome == "APPLIED_CONFIRMED" and resp.pdf_sha256_echo == payload.sha256 else "FAIL",
        "outcome": resp.outcome,
        "receipt": resp.receipt,
        "pdf_size_bytes": payload.size_bytes,
        "pdf_sha256_matched": resp.pdf_sha256_echo == payload.sha256,
        "real_application_sent": False,
    }


def _credentials(args: argparse.Namespace) -> dict[str, Any]:
    if RuntimeTarget(args.runtime) is not RuntimeTarget.LOCAL:
        raise ValueError("Desktop credential store is only available with --runtime local")
    op_id = args.operator_id or desktop_defaults()["AKY_OPERATOR_ID"]
    store = default_desktop_secret_store()
    if args.cred_action == "status":
        return store.status(op_id)
    if args.cred_action == "delete":
        removed = store.delete(op_id)
        return {"operator_id": op_id, "deleted": removed}
    # set: read strictly from hidden prompt or stdin pipe; never pass secrets on CLI argv!
    raw = getpass.getpass(f"Service secret for {op_id}: ") if sys.stdin.isatty() else sys.stdin.readline()
    store.store(op_id, raw.strip())
    return store.status(op_id) | {"stored": True}


NEXT = {
    "DONE": "Finished. Nothing is left that this operator may do.",
    "PAUSED": "Work is left. Run the same command again; it goes on where it stopped.",
    "BLOCKED": "Stopped by a switch or a permission. Do not retry. Report the code to the owner.",
    "ERROR": "The bridge did not answer as expected. Run the same command once more; if the code comes back, report it.",
}
EXIT = {"DONE": 0, "PAUSED": 3, "BLOCKED": 2, "ERROR": 1}


def _go(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    if RuntimeTarget(args.runtime) is RuntimeTarget.LOCAL:
        executor = _local_executor_from_args(args)
        return executor.run_batch(max_jobs=args.max_jobs, max_minutes=args.max_minutes, driver=args.driver)

    if not 1 <= args.max_jobs <= 50:
        raise ValueError("--max-jobs must be 1 to 50")
    cfg = _config_from_args(args)
    if cfg.mode is not OperatorMode.DRY_RUN:
        raise ValueError("Batches work in DRY_RUN only")
    ended: list[str] = []

    def _on_stop(*_a: object) -> None:
        if not ended:
            ended.append("INTERRUPTED")

    before_term = signal.signal(signal.SIGTERM, _on_stop)  # finish this job, then pause
    before_int = signal.signal(signal.SIGINT, _on_stop)
    try:
        # DRY_RUN: every form is the synthetic one on this machine. No page of an employer is opened.
        with OperatorBridgeClient(cfg) as bridge, SyntheticPortalServer() as portal:
            name, opened = open_driver(portal.base_url, args.driver, browser_channel=args.browser)
            with opened as submitter:
                operator = BatchOperator(bridge, submitter, should_stop=lambda: ended[0] if ended else None)
                report = operator.run(args.max_jobs, args.max_minutes)
    finally:
        signal.signal(signal.SIGTERM, before_term)
        signal.signal(signal.SIGINT, before_int)
    out = {"mode": cfg.mode.value, "driver": name} | report.as_dict() | {"next": NEXT[report.state]}
    return out, EXIT[report.state]


def _run(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    """Motor B in one command. Safe to repeat: postings and documents are matched, nothing is applied twice."""
    if RuntimeTarget(args.runtime) is RuntimeTarget.LOCAL:
        executor = _local_executor_from_args(args)
        return executor.run_full(
            postings_dir=Path(args.postings) if args.postings else None,
            out_dir=Path(args.out) if args.out else None,
            wait_minutes=args.wait_minutes,
            max_jobs=args.max_jobs,
            max_minutes=args.max_minutes,
            driver=args.driver,
        )

    cfg = _config_from_args(args)
    if cfg.mode is not OperatorMode.DRY_RUN:
        raise ValueError("Batches work in DRY_RUN only")
    out: dict[str, Any] = {"mode": cfg.mode.value}
    postings_path = Path(args.postings or "~/aky-postings").expanduser()
    out_path = Path(args.out or "~/aky-packages")
    with OperatorBridgeClient(cfg) as bridge:
        bridge.doctor(enforce_mode_match=True)
        out["intake"] = (
            platform.intake(bridge, postings_path) if postings_path.exists() else {"accepted": 0, "refused": []}
        )
        out["documents"] = platform.collect(bridge, out_path, args.wait_minutes)
    applied, code = _go(args)
    out["applications"] = applied
    out["state"], out["code"] = applied["state"], applied["code"]
    if code == 0 and out["documents"]["pending"]:
        out["state"], out["code"], code = "PAUSED", "ENGINE_STILL_WORKING", EXIT["PAUSED"]
    out["next"] = NEXT[out["state"]]
    return out, code


def _apply_channel(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    if RuntimeTarget(args.runtime) is RuntimeTarget.LOCAL:
        executor = _local_executor_from_args(args)
        return executor.apply_channel(job_id=args.job_id, channel=args.channel, driver=args.driver)

    cfg = _config_from_args(args)
    if cfg.mode is not OperatorMode.DRY_RUN:
        raise ValueError("Channels work in DRY_RUN only")
    with OperatorBridgeClient(cfg) as bridge:
        found = from_records(bridge, args.job_id, args.channel)
        if "refused" in found:
            refused = {"job_id": args.job_id, "outcome": "REFUSED", "code": found["refused"], "real_applications": 0}
            return {"mode": cfg.mode.value} | refused | {"channels": found["channels"]}, 3
        with SyntheticPortalServer() as portal:
            _, opened = open_driver(portal.base_url, args.driver, browser_channel=args.browser)
            with opened as submitter:
                out = apply_on_channel(
                    bridge,
                    submitter,
                    job_id=args.job_id,
                    target_url=found["target_url"],
                    company=found["company"],
                    title=found["title"],
                )
    return {"mode": cfg.mode.value} | out, 0 if out["outcome"] == "CONFIRMED" else 3


def _dispatch_bridge(args: argparse.Namespace) -> dict[str, Any]:
    cfg = _config_from_args(args)
    with OperatorBridgeClient(cfg) as bridge:
        cmd = args.command
        if cmd == "intake-batch":
            return platform.intake(bridge, Path(args.postings).expanduser())
        if cmd == "request-docs":
            return bridge.request_documents(args.job_id)
        if cmd == "flow":
            return {"items": bridge.flow()}
        if cmd == "deliver":
            return platform.deliver(bridge, args.job_id, Path(args.out))
        if cmd == "platforms":
            return {"platforms": bridge.platforms()}
        if cmd == "doctor":
            return bridge.doctor(enforce_mode_match=True)
        if cmd == "queue":
            return bridge.queue(limit=args.limit, cursor=args.cursor, status=args.status)
        if cmd == "status":
            return bridge.status()
        if cmd == "intake":
            return bridge.intake(
                source=args.source,
                url=args.url,
                title=args.title,
                employer=args.employer,
                location=args.location,
                full_text=args.full_text,
                requisition_id=args.requisition_id,
                observed_at=args.observed_at or _now_iso(),
                idempotency_key=args.idempotency_key,
            )
        if cmd == "claim":
            lease = bridge.claim(args.job_id, args.expected_revision, idempotency_key=args.idempotency_key)
            return {
                "job_id": lease.job_id,
                "application_id": lease.application_id,
                "lease_id": lease.lease_id,
                "expires_at": lease.expires_at,
                "fencing_token": lease.fencing_token,
                "revision": lease.revision,
                "work": lease.work,
            }
        if cmd == "heartbeat":
            return bridge.heartbeat(
                args.job_id, args.lease_id, args.fencing_token, idempotency_key=args.idempotency_key
            )
        if cmd == "jd":
            return bridge.update_jd(
                args.job_id,
                args.lease_id,
                args.fencing_token,
                args.expected_revision,
                source_url=args.source_url,
                observed_at=args.observed_at or _now_iso(),
                full_text=args.full_text,
                idempotency_key=args.idempotency_key,
            )
        if cmd == "fetch-pack":
            pack = bridge.fetch_pack(args.job_id, args.lease_id, args.fencing_token, args.expected_revision)
            return {
                "job_id": pack.job_id,
                "application_id": pack.application_id,
                "revision": pack.revision,
                "cv_version": pack.cv_version,
                "master": pack.master,
                "content_hash": pack.content_hash,
                "file_count": len(pack.files),
                "expires_at": pack.expires_at,
            }
        if cmd == "result":
            receipt: dict[str, Any] | None = None
            if args.receipt_id and args.receipt_kind:
                receipt = {"id": args.receipt_id, "kind": args.receipt_kind}
                if args.receipt_kind == "USER_CONFIRMED":
                    receipt["user_confirmed"] = bool(args.user_confirmed)
            return bridge.report_result(
                args.job_id,
                args.lease_id,
                args.fencing_token,
                args.expected_revision,
                outcome=args.outcome,
                observed_at=args.observed_at or _now_iso(),
                receipt=receipt,
                idempotency_key=args.idempotency_key,
            )
        if cmd == "release":
            return bridge.release(
                args.job_id, args.lease_id, args.fencing_token, reason=args.reason, idempotency_key=args.idempotency_key
            )
        raise ValueError(f"Unsupported command: {cmd}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    out: dict[str, Any]
    args = parser.parse_args(list(argv) if argv is not None else None)
    code = 0
    try:
        if args.command == "go":
            out, code = _go(args)
        elif args.command == "run":
            out, code = _run(args)
        elif args.command == "apply-channel":
            out, code = _apply_channel(args)
        elif args.command == "credentials":
            out = _credentials(args)
        elif args.command == "rehearsal":
            out = rehearse(args.driver)
            code = 0 if out["result"] == "PASS" else 1
        elif args.command == "auth-check":
            res = AuthRegistry().resolve(args.platform, target_url=args.url)
            out = {
                "platform": res.platform,
                "status": res.status.value,
                "gate": res.gate.value,
                "reason": res.reason,
            }
        elif args.command == "synthetic-selftest":
            out = _run_synthetic_selftest()
        else:
            out = _dispatch_bridge(args)
        print(json.dumps(out, indent=2, sort_keys=True))
        return code
    except LockAcquisitionError as exc:
        # The same shape as every other stop, so that the agent reads `state` and `code`.
        print(json.dumps({"state": "BLOCKED", "code": "LOCK_BUSY", "detail": str(exc)}))
        return 2
    except (BridgeError, SecretStoreError, ValueError) as exc:
        error = exc.code if isinstance(exc, BridgeError) else "INVALID_CONFIG"
        print(json.dumps({"error": error, "detail": str(exc)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
