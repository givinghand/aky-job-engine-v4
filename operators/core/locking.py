"""Cross-platform advisory file lock for AKY V4 operators.

Replaces Windows-only ``msvcrt`` locking with a unified implementation:
- POSIX (Linux / macOS): ``fcntl.flock`` (non-blocking exclusive lock).
- Windows: ``msvcrt.locking`` (non-blocking byte-range lock on byte 0).

Database leases (``aky.job_leases``) remain the authoritative concurrency lock across
multiple machines and stateless cloud runs; this file lock guards local multi-process
overlap on a single workstation or container.
"""

from __future__ import annotations

import os
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Protocol


class LockAcquisitionError(RuntimeError):
    """Raised when an operator process cannot acquire the local lock file."""


class LockBackend(Protocol):
    name: str

    def try_lock(self, fh: IO[bytes]) -> bool: ...

    def unlock(self, fh: IO[bytes]) -> None: ...


class PosixFcntlBackend:
    name = "posix-fcntl"

    def try_lock(self, fh: IO[bytes]) -> bool:
        if sys.platform == "win32":
            raise RuntimeError("PosixFcntlBackend is not available on Windows")
        import fcntl

        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            return False

    def unlock(self, fh: IO[bytes]) -> None:
        if sys.platform == "win32":
            raise RuntimeError("PosixFcntlBackend is not available on Windows")
        import fcntl

        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


class WindowsMsvcrtBackend:
    name = "windows-msvcrt"

    def try_lock(self, fh: IO[bytes]) -> bool:
        if sys.platform != "win32":
            raise RuntimeError("WindowsMsvcrtBackend is only available on Windows")
        import msvcrt

        fh.seek(0)
        if fh.seek(0, os.SEEK_END) == 0:
            fh.write(b"\0")
            fh.flush()
        fh.seek(0)
        try:
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False

    def unlock(self, fh: IO[bytes]) -> None:
        if sys.platform != "win32":
            raise RuntimeError("WindowsMsvcrtBackend is only available on Windows")
        import msvcrt

        fh.seek(0)
        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)


def default_lock_backend(platform_name: str | None = None) -> LockBackend:
    plat = platform_name if platform_name is not None else sys.platform
    if plat.startswith("win"):
        return WindowsMsvcrtBackend()
    return PosixFcntlBackend()


@dataclass
class CrossPlatformLock:
    """Non-blocking or bounded-wait cross-platform file lock."""

    path: Path
    timeout_seconds: float = 0.0
    poll_interval_seconds: float = 0.05
    backend: LockBackend | None = None
    _handle: IO[bytes] | None = None

    def _backend(self) -> LockBackend:
        if self.backend is None:
            self.backend = default_lock_backend()
        return self.backend

    @property
    def backend_name(self) -> str:
        return self._backend().name

    @property
    def is_locked(self) -> bool:
        return self._handle is not None

    def acquire(self) -> None:
        if self._handle is not None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Open without O_APPEND semantics so byte 0 can be locked cleanly and metadata written at offset 1,
        # while preserving ``fh.name`` as the file path string for lock backends.
        fh = open(self.path, "r+b", opener=lambda p, _f: os.open(p, os.O_RDWR | os.O_CREAT, 0o600))
        deadline = time.monotonic() + max(0.0, self.timeout_seconds)
        backend = self._backend()
        try:
            while True:
                if backend.try_lock(fh):
                    # Preserve byte 0 (locked by msvcrt on Windows) and write PID metadata starting at byte 1.
                    fh.seek(1)
                    fh.write(f"pid={os.getpid()}\n".encode("ascii"))
                    fh.truncate()
                    fh.flush()
                    self._handle = fh
                    return
                if time.monotonic() >= deadline:
                    raise LockAcquisitionError(f"LOCK_BUSY:{self.path.name}")
                time.sleep(self.poll_interval_seconds)
        except Exception:
            fh.close()
            raise

    def release(self) -> None:
        fh = self._handle
        if fh is None:
            return
        self._handle = None
        try:
            self._backend().unlock(fh)
        finally:
            fh.close()

    def __enter__(self) -> CrossPlatformLock:
        self.acquire()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.release()


@contextmanager
def operator_process_lock(
    lock_dir: Path,
    operator_id: str,
    *,
    timeout_seconds: float = 0.0,
    backend: LockBackend | None = None,
) -> Iterator[CrossPlatformLock]:
    """Acquire an operator-scoped cross-platform process lock."""
    safe_name = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in operator_id)
    lock = CrossPlatformLock(
        path=lock_dir / f"aky-operator-{safe_name}.lock",
        timeout_seconds=timeout_seconds,
        backend=backend,
    )
    with lock:
        yield lock
