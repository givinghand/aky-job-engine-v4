"""One opportunity on one more channel: reserve the target, check the documents, ask before the button, report.

The ledger in the database decides whether this target may still be used: the same posting can go out on several
independent channels, the same real form only once. DRY_RUN only; the form is the synthetic one on this machine.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from .bridge_client import ApplicationPack, BridgeError, OperatorBridgeClient, PackFile
from .config import OperatorMode
from .pdf_upload import verify_v18_pack_pdfs
from .platform_state import WALL_STATUS, handoff_code, platform_key, tell
from .workflow import PortalSubmissionRequest, PortalSubmitter, infer_platform

LINK_EXPIRED = {400, 401, 403, 404, 410}


def _files(data: dict[str, Any]) -> tuple[PackFile, ...]:
    return tuple(
        PackFile(str(f["kind"]), str(f["name"]), str(f["sha256"]), str(f["url"])) for f in data.get("files", [])
    )


def from_records(bridge: OperatorBridgeClient, job_id: int, channel: str | None = None) -> dict[str, Any]:
    """Channel and form address out of the posting records. Never a guessed or built address: no record, or more than
    one target on the channel, means no attempt."""
    try:
        seen = bridge.job_channels(job_id)
    except BridgeError as exc:
        return {"refused": exc.code, "channels": []}
    offered = {str(c["channel_key"]): c for c in seen["channels"]}
    names = sorted(offered)
    if channel is None:
        usable = [k for k, c in offered.items() if not c["blockers"]]
        if len(usable) != 1:
            code = "CHOOSE_A_CHANNEL" if usable else "NO_OPEN_CHANNEL"
            return {"refused": code, "channels": names}
        channel = usable[0]
    entry = offered.get(channel)
    if entry is None:
        return {"refused": "CHANNEL_NOT_ON_RECORD", "channels": names}
    if entry["ambiguous"] or not entry["url"]:
        return {"refused": "AMBIGUOUS_TARGET", "channels": names}
    return {
        "target_url": str(entry["url"]),
        "company": str(seen["company"]),
        "title": str(seen["title"]),
        "channels": names,
    }


def apply_on_channel(
    bridge: OperatorBridgeClient, submitter: PortalSubmitter, *, job_id: int, target_url: str, company: str, title: str
) -> dict[str, Any]:
    """Codes and numbers only in the answer."""
    channel = platform_key(target_url)
    out: dict[str, Any] = {"job_id": job_id, "channel_key": channel, "real_applications": 0}
    try:
        held = bridge.reserve_submission(job_id, target_url, company, title, channel)
    except BridgeError as exc:
        return out | {"outcome": "REFUSED", "code": exc.code}
    sid, token = int(held["submission_id"]), int(held["fencing_token"])
    out["submission_id"] = sid
    pressed = False

    def before_submit() -> None:
        nonlocal pressed
        bridge.submission_submitting(sid, token)
        pressed = True

    try:
        files, refreshed = _files(held), False
        while True:
            try:
                buffers = {f.kind: bridge.download_pack_file(f) for f in files if f.kind.endswith("_pdf")}
                break
            except BridgeError as exc:
                if exc.code == "SHA256_MISMATCH":
                    bridge.submission_problem(sid, token, "HASH_MISMATCH")
                    return out | {"outcome": "RELEASED", "code": exc.code}
                if refreshed or exc.status_code not in LINK_EXPIRED:
                    raise
                files, refreshed = _files(bridge.submission_documents(sid, token)), True
        pack = ApplicationPack(
            job_id,
            0,
            int(held["revision"]),
            target_url,
            int(held["cv_version"]),
            "V18",
            "",
            files,
            str(held.get("expires_at", "")),
        )
        pdfs = verify_v18_pack_pdfs(pack, buffers, expected_job_id=job_id, expected_revision=int(held["revision"]))
        answer = submitter.submit(
            PortalSubmissionRequest(
                job_id=job_id, application_id=0, platform=infer_platform(target_url), apply_url=target_url,
                mode=OperatorMode.DRY_RUN, cv_pdf=pdfs["cv_pdf"], cover_letter_pdf=pdfs.get("cover_letter_pdf"),
                auth_headers={}, before_submit=before_submit, channel=channel,
            )
        )  # fmt: skip
        if not answer.submitted_attempt_started:
            code = handoff_code("UNKNOWN_QUESTION" if answer.questions else "FORM_NOT_UNDERSTOOD", answer.portal_code)
            wall = {401: "LOGIN_REQUIRED", 403: "ACCESS_DENIED"}.get(answer.http_status)
            bridge.submission_result(sid, token, "NOT_SENT")
            if wall:
                tell(bridge, channel, WALL_STATUS[wall])
            return out | {"outcome": "HANDOFF", "code": wall or code}
        confirmed = (
            answer.outcome == "APPLIED_CONFIRMED"
            and answer.receipt is not None
            and answer.pdf_sha256_echo == pdfs["cv_pdf"].sha256
        )
        state = bridge.submission_result(
            sid, token, "CONFIRMED" if confirmed else "UNCERTAIN", answer.receipt if confirmed else None
        )["state"]
        return out | {"outcome": state, "code": "", "at": datetime.now(UTC).isoformat()}
    except Exception as exc:
        code = exc.code if isinstance(exc, BridgeError) else type(exc).__name__
        try:
            bridge.submission_result(sid, token, "UNCERTAIN" if pressed else "NOT_SENT")
        except BridgeError as second:  # the reservation ends by itself, and the bridge draws the same conclusion
            code = f"{code}/{second.code}"
        return out | {"outcome": "UNCERTAIN" if pressed else "RETRY_LATER", "code": code}
