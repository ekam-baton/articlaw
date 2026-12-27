"""Workspace path guard (T-008, design record Q7). ``guard_db_path`` (T-006A) is separate.

Every path is the configured workspace root plus fixed segments, a validated job id, a hex digest
or a hex inbox id. On POSIX each component is opened relative to its parent with ``O_NOFOLLOW``
and later operations use that descriptor, so check and use are one step. On Windows the check is
``lstat`` based and best effort.
"""

from __future__ import annotations

import hashlib
import os
import re
import stat
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO, Final

from core.ingest.errors import IngestStorageError

__all__ = ["GuardedDir", "check_staged_file", "guarded_dir"]

_PART_RE: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.\-]{0,127}", re.ASCII)
_POSIX: Final = os.name == "posix"
_NOFOLLOW: Final = getattr(os, "O_NOFOLLOW", 0)
_BINARY: Final = getattr(os, "O_BINARY", 0)


def _check_part(part: str) -> str:
    if not isinstance(part, str) or _PART_RE.fullmatch(part) is None or ".." in part:
        raise IngestStorageError("unsafe workspace path component")
    return part


def _is_link(info: os.stat_result) -> bool:
    attributes = getattr(info, "st_file_attributes", 0)
    return stat.S_ISLNK(info.st_mode) or bool(attributes & 0x400)


class GuardedDir:
    """A directory proven to lie inside the workspace. File names are single safe components."""

    def __init__(self, path: Path, fd: int | None) -> None:
        self.path = path
        self._fd = fd

    def _target(self, name: str) -> tuple[str, int | None]:
        _check_part(name)
        return (name, self._fd) if self._fd is not None else (str(self.path / name), None)

    def lstat(self, name: str) -> os.stat_result | None:
        target, fd = self._target(name)
        try:
            return os.stat(target, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            return None

    def regular_file(self, name: str) -> os.stat_result | None:
        """``None`` if absent; refuses links, non-regular files and hard links."""
        info = self.lstat(name)
        if info is None:
            return None
        if _is_link(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
            raise IngestStorageError("a workspace file is not a plain file")
        return info

    def create(self, name: str) -> BinaryIO:
        """A new private file, opened for reading and writing. Fails if it exists."""
        target, fd = self._target(name)
        flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | _NOFOLLOW | _BINARY
        handle = os.open(target, flags, 0o600, dir_fd=fd)
        try:
            if _POSIX:
                os.fchmod(handle, 0o600)
            return os.fdopen(handle, "w+b")
        except BaseException:
            os.close(handle)
            raise

    def open_read(self, name: str) -> BinaryIO:
        if self.regular_file(name) is None:
            raise FileNotFoundError("absent")
        target, fd = self._target(name)
        handle = os.open(target, os.O_RDONLY | _NOFOLLOW | _BINARY, dir_fd=fd)
        try:
            info = os.fstat(handle)  # the opened file, not what the name points to now
            if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
                raise IngestStorageError("a workspace file is not a plain file")
            return os.fdopen(handle, "rb")
        except BaseException:
            os.close(handle)
            raise

    def publish(self, name: str, destination: GuardedDir, new_name: str) -> None:
        source, source_fd = self._target(name)
        target, target_fd = destination._target(new_name)
        os.replace(source, target, src_dir_fd=source_fd, dst_dir_fd=target_fd)

    def unlink(self, name: str) -> None:
        target, fd = self._target(name)
        os.unlink(target, dir_fd=fd)

    def scan(self) -> Generator[str, None, None]:
        """Entry names, read lazily so that a caller can stop at a bound."""
        with os.scandir(self._fd if self._fd is not None else self.path) as entries:
            for entry in entries:
                yield entry.name

    def fsync(self) -> None:
        """Persist directory entries. POSIX only; Windows has no equivalent used here."""
        if self._fd is not None:
            os.fsync(self._fd)


@contextmanager
def guarded_dir(
    root: Path, *parts: str, create: bool = False, created: list[bool] | None = None
) -> Iterator[list[GuardedDir]]:
    """Yield the chain ``[root, root/p1, ...]``. ``created`` receives one flag per part."""
    chain: list[GuardedDir] = []
    handles: list[int] = []
    try:
        path = root
        chain.append(GuardedDir(path, _open_directory(path, None, handles)))
        for part in parts:
            _check_part(part)
            parent = chain[-1]
            path = path / part
            made = False
            info = parent.lstat(part)
            if info is None:
                if not create:
                    raise FileNotFoundError("absent")
                target, fd = parent._target(part)
                try:
                    os.mkdir(target, 0o700, dir_fd=fd)
                    made = True
                except FileExistsError:
                    pass
                info = parent.lstat(part)
            if info is None or _is_link(info) or not stat.S_ISDIR(info.st_mode):
                raise IngestStorageError("a workspace directory is not a real directory")
            child = _open_directory(path, parent, handles)
            chain.append(GuardedDir(path, child))
            if made and child is not None:
                os.fchmod(child, 0o700)
            if created is not None:
                created.append(made)
        yield chain
    finally:
        for handle in reversed(handles):
            os.close(handle)


def _open_directory(path: Path, parent: GuardedDir | None, handles: list[int]) -> int | None:
    if not _POSIX:
        return None
    flags = os.O_RDONLY | os.O_DIRECTORY | _NOFOLLOW
    if parent is None:
        handle = os.open(path, flags)
    else:
        target, fd = parent._target(path.name)
        handle = os.open(target, flags, dir_fd=fd)
    handles.append(handle)
    return handle


def check_staged_file(root: Path, job_id: str, sha256: str, size: int) -> None:
    """Raise ``IngestStorageError`` unless ``input/<sha256>.pdf`` is a plain file with exactly
    these bytes. A missing, linked, resized or altered file is refused."""
    try:
        with (
            guarded_dir(root, "jobs", job_id, "input") as chain,
            chain[-1].open_read(sha256 + ".pdf") as handle,
        ):
            if os.fstat(handle.fileno()).st_size != size:
                raise IngestStorageError()
            digest = hashlib.sha256()
            while chunk := handle.read(1024 * 1024):
                digest.update(chunk)
            if digest.hexdigest() != sha256:
                raise IngestStorageError()
    except OSError:
        raise IngestStorageError() from None
