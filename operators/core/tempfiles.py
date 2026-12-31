"""Cross-platform secure temporary file & workspace management.

Ensures temporary files created during local or cloud operator runs:
- live inside an isolated directory with restrictive POSIX permissions (0o700),
- never escape the workspace via path traversal,
- are overwritten (zeroed) and deleted cleanly on exit or error across Linux and Windows.
"""

from __future__ import annotations

import os
import shutil
import stat
import sys
import tempfile
from pathlib import Path
from typing import Any


def _handle_remove_readonly(func: Any, path: str, _exc: Any) -> None:
    """Ensure read-only temporary files on Windows can still be removed safely."""
    try:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
        func(path)
    except OSError:
        pass


def secure_delete_file(path: Path) -> None:
    """Best-effort zero-overwrite and unlink of a temporary file."""
    if not path.is_file():
        return
    try:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
        size = path.stat().st_size
        if size > 0:
            with path.open("r+b") as fh:
                fh.write(b"\x00" * size)
                fh.flush()
    except OSError:
        pass
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


class SecureTempWorkspace:
    """Context-managed temporary directory with guaranteed cross-platform cleanup."""

    def __init__(self, prefix: str = "aky-op-", base_dir: Path | None = None) -> None:
        self._prefix = prefix
        self._base_dir = base_dir
        self._root: Path | None = None
        self._created_files: list[Path] = []

    @property
    def root(self) -> Path:
        if self._root is None:
            raise RuntimeError("SecureTempWorkspace is not open; use as a context manager")
        return self._root

    def open(self) -> Path:
        if self._root is not None:
            return self._root
        if self._base_dir is not None:
            self._base_dir.mkdir(parents=True, exist_ok=True)
        raw = tempfile.mkdtemp(prefix=self._prefix, dir=str(self._base_dir) if self._base_dir else None)
        root = Path(raw)
        if not sys.platform.startswith("win"):
            os.chmod(root, 0o700)
        self._root = root
        return root

    def write_bytes(self, filename: str, payload: bytes) -> Path:
        """Write bytes safely inside the workspace; rejects path traversal."""
        if not filename or "/" in filename or "\\" in filename or filename in {".", ".."}:
            raise ValueError(f"Unsafe temporary filename: {filename!r}")
        target = (self.root / filename).resolve()
        if target.parent != self.root.resolve():
            raise ValueError("Path traversal detected")
        target.write_bytes(payload)
        if not sys.platform.startswith("win"):
            os.chmod(target, 0o600)
        self._created_files.append(target)
        return target

    def cleanup(self) -> None:
        root = self._root
        if root is None:
            return
        self._root = None
        for file_path in reversed(self._created_files):
            secure_delete_file(file_path)
        self._created_files.clear()
        if root.exists():
            for child in sorted(root.rglob("*"), reverse=True):
                if child.is_file():
                    secure_delete_file(child)
            shutil.rmtree(root, onerror=_handle_remove_readonly)

    def __enter__(self) -> SecureTempWorkspace:
        self.open()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.cleanup()
