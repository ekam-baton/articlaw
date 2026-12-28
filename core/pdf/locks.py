"""Cross-process advisory locks for PDF extraction scratch coordination.

A lock is held by whoever needs exclusive access to a job's scratch. The operating
system releases it when the last process/file descriptor holding it exits, so a crashed
supervisor or worker cannot leave a stale lease behind. The lock is non-blocking so a
reconciler can skip live work instead of waiting.
"""

from __future__ import annotations

import errno
import os
import sys
from pathlib import Path

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

_BUSY_ERRNOS = frozenset({errno.EACCES, errno.EAGAIN, errno.EDEADLK})


class JobLock:
    """Non-blocking cross-process advisory lock for one job scratch directory.

    The caller holds the lock until ``release``; the OS releases it if the process
    exits. Acquisition and release are single OS lock operations, with no
    check-then-write window. The lock file is not unlinked on release: unlinking it
    could create a new inode and a new lock while another process still uses the old
    one.
    """

    def __init__(self, path: Path) -> None:
        self._path = path
        self._fd: int | None = None

    def acquire(self) -> bool:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self._path, os.O_RDWR | os.O_CREAT, 0o666)
        try:
            if os.fstat(fd).st_size == 0:
                os.write(fd, b"\0")
            os.lseek(fd, 0, os.SEEK_SET)
            if sys.platform == "win32":
                try:
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                except OSError as exc:
                    if exc.errno in _BUSY_ERRNOS:
                        os.close(fd)
                        return False
                    raise
            else:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    os.close(fd)
                    return False
            self._fd = fd
            return True
        except BaseException:
            os.close(fd)
            raise

    def release(self) -> None:
        fd = self._fd
        if fd is None:
            return
        self._fd = None
        try:
            if sys.platform == "win32":
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)
