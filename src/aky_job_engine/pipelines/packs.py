"""Makes a CV pack again from its record, and holds or releases its files.

A record keeps the posting text of its day, the fingerprint of the V18 text and the version of the profile. The same input
gives the same PDF, byte for byte. If the rules of the engine have changed since, the text differs and nothing is stored:
a pack that is not the one that was sent never takes its place.
"""

from __future__ import annotations

import os
import re
import shutil
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from ..adapters.storage import Storage
from ..database import Conn, audit, one, scalar
from ..settings import Settings
from . import profile, tailor, validate


class PackError(RuntimeError):
    pass


@contextmanager
def _profile(store: Storage, version: str) -> Iterator[None]:
    """The profile the pack was made with. It is checked as a whole: its version is the fingerprint of all its files."""
    if not version or version == os.environ.get("AKY_PROFILE_VERSION", ""):
        yield
        return
    if not re.fullmatch(r"[0-9a-f]{16}", version):
        raise PackError("PROFILE_VERSION_UNKNOWN")
    before = os.environ.get("AKY_PROFILE_DIR")
    folder = Path(tempfile.mkdtemp(prefix="profile-"))
    try:
        profile.fetch_version(store, version, folder)
        os.environ["AKY_PROFILE_DIR"] = str(folder)
        yield
    finally:
        if before is None:
            os.environ.pop("AKY_PROFILE_DIR", None)
        else:
            os.environ["AKY_PROFILE_DIR"] = before
        shutil.rmtree(folder, ignore_errors=True)


def make_again(s: Settings, store: Storage, v: dict[str, Any]) -> tuple[str, tailor.Pack]:
    """SAME_FILES or SAME_TEXT with the pack in memory. Stores nothing."""
    given = v["build_input"]
    if not given.get("text"):
        raise PackError("NO_BUILD_INPUT")
    with _profile(store, given.get("profile_version", "")):
        if v["master_sha256"] and validate.master_hash() != v["master_sha256"]:
            raise PackError("OTHER_V18_TEXT")
        pack = tailor.render(s, given["title"], given["company"], given["text"], given["family"])
    if pack.content_hash != v["content_hash"]:
        raise PackError("RULES_CHANGED_SINCE")
    pdfs = ("cv_pdf", "cover_letter_pdf")  # a DOCX carries the time it was written
    same = all(pack.hashes[k] == v["file_hashes"].get(k) for k in pdfs)
    return ("SAME_FILES" if same else "SAME_TEXT"), pack


def restore(conn: Conn, s: Settings, store: Storage, variant_id: int) -> str:
    """Puts deleted files back in their old place. Their time to stay starts again."""
    v = one(conn, "select * from cv_variants where id = %s for update", (variant_id,))
    missing = scalar(conn, "select files_missing from cv_packs where variant_id = %s", (variant_id,))
    if v["files_deleted_at"] is None and not missing:
        return "FILES_ARE_THERE"
    how, pack = make_again(s, store, v)
    paths = {
        r["kind"]: r["path"]
        for r in conn.execute(
            "select kind, path from cv_files where variant_id = %s and (deleted_at is not null or missing_since is not null)",
            (variant_id,),
        ).fetchall()
    }
    tailor.keep_files(conn, store, variant_id, {k: paths[k] for k in pack.files if k in paths}, pack)
    conn.execute("update cv_variants set files_deleted_at = null, restored_at = now() where id = %s", (variant_id,))
    audit(conn, "cv_variants", variant_id, "FILES_MADE_AGAIN", {"how": how})
    conn.commit()
    return how


def check(conn: Conn, s: Settings, store: Storage) -> dict[str, int]:
    """Can every pack be made again? Works in memory, changes nothing, prints counts only."""
    out: dict[str, int] = {}
    for v in conn.execute("select * from cv_variants where passed order by id").fetchall():
        try:
            how = make_again(s, store, v)[0]
        except (PackError, profile.ProfileError) as exc:
            how = str(exc)
        out[how] = out.get(how, 0) + 1
    return out


def hold(conn: Conn, job_id: int, on: bool, actor: str) -> int:
    n = conn.execute(
        "update cv_variants set held_by = %s where job_id = %s and (held_by is null) = %s",
        (actor if on else None, job_id, on),
    ).rowcount
    audit(conn, "job_postings", job_id, "CV_HELD" if on else "CV_RELEASED", {"packs": n}, actor)
    conn.commit()
    return n
