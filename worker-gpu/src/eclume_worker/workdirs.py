"""Job work directories: a lock held for the life of the job tells a live directory from an orphan.

A killed worker (OOM, power loss) never reaches the `finally` that removes its directory, and the
container layer under `work_dir` survives the restart, so the source and the WAVs of a meeting would
outlive the recording. Every directory is claimed with an exclusive `flock` on the directory itself,
held until the job ends; the kernel drops it when the process dies, so at startup a directory whose
lock can be taken belongs to nobody and goes. Two processes can share one `work_dir` for that reason:
a held lock is skipped, never deleted.

`.claim.lock` serialises the creation (`mkdtemp` + lock) with the sweep, so a directory that is
created but not yet locked is never taken for an orphan.
"""

from __future__ import annotations

import contextlib
import fcntl
import logging
import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

CLAIM_LOCK = ".claim.lock"
MARKER = ".eclume-workdir"
# Directories made before the marker: `<recording uuid>-<mkdtemp suffix>` and `eclume-dictation-<suffix>`.
# `original` and `metadata` are 8 characters too: other data a shared `work_dir` holds, never a suffix.
_LEGACY_NAME = re.compile(
    r"^(?:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}-|eclume-dictation-)(?!original$|metadata$)[a-z0-9_]{8}$"
)


_RECORDING_PREFIX = re.compile(r"^([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})-")


def recording_of(entry: Path) -> str | None:
    """The recording a job directory (`<recording uuid>-<suffix>`) belongs to; a dictation's has none."""
    found = _RECORDING_PREFIX.match(entry.name)
    return found.group(1) if found else None


def _is_ours(entry: Path) -> bool:
    """The worker created it: the marker is inside, or the name is one its own `mkdtemp` produced."""
    return (entry / MARKER).is_file() or bool(_LEGACY_NAME.match(entry.name))


@dataclass
class WorkdirClaim:
    """A job directory and the lock that keeps the sweep away from it."""

    path: Path
    _fd: int

    def release(self) -> None:
        """Remove the directory, then drop the lock (the order keeps a sweep from racing the removal)."""
        shutil.rmtree(self.path, ignore_errors=True)
        with contextlib.suppress(OSError):
            os.close(self._fd)


@contextlib.contextmanager
def _claim_lock(root: Path):  # noqa: ANN202 — a generator context manager
    root.mkdir(parents=True, exist_ok=True)
    fd = os.open(root / CLAIM_LOCK, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def claim_workdir(root: Path, prefix: str) -> WorkdirClaim:
    """Create a directory under `root` and hold an exclusive lock on it until `release`."""
    with _claim_lock(root):
        path = Path(tempfile.mkdtemp(prefix=prefix, dir=root))
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            (path / MARKER).touch()
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            shutil.rmtree(path, ignore_errors=True)
            raise
    return WorkdirClaim(path, fd)


def sweep_orphans(root: Path) -> list[Path]:
    """Remove the job directories under `root` that no live process holds; return them.

    Files and directories the worker did not create are left alone: `work_dir` may be shared.
    """
    if not root.is_dir():
        return []
    removed: list[Path] = []
    with _claim_lock(root):
        for entry in sorted(root.iterdir()):
            try:
                if entry.is_symlink() or not entry.is_dir() or not _is_ours(entry):
                    continue
                fd = os.open(entry, os.O_RDONLY | os.O_DIRECTORY)
            except OSError as error:
                logger.warning("skipped %s in the work directory sweep: %s", entry.name, error)
                continue
            try:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    continue  # held by a live process
                shutil.rmtree(entry, ignore_errors=True)
                removed.append(entry)
                logger.warning("removed the job directory %s left by a process that died", entry.name)
            finally:
                os.close(fd)
    return removed
