"""The upload inbox (T-008, Q8 and Q8a): opaque ids only, explicit discard only.

Nothing here deletes by age. ``max_pending`` and ``max_total_bytes`` are best-effort admission
control, not a strict storage bound: a crash during a save, or concurrent writers, can leave the
inbox above them until the owner discards the leftovers.
"""

from __future__ import annotations

import hashlib
import re
import secrets
import time
from contextlib import closing, suppress
from dataclasses import dataclass
from typing import BinaryIO, Final

from core.audit import AuditLog
from core.ingest.errors import (
    InboxFull,
    InboxNotFound,
    IngestStorageError,
    InvalidInboxId,
)
from core.ingest.limits import GIB, IngestConfig
from core.ingest.paths import GuardedDir, guarded_dir
from core.ingest.service import copy_and_hash
from core.job_store import JobStore

__all__ = [
    "InboxEntry",
    "InboxId",
    "InboxListing",
    "InboxReport",
    "InboxSaveUnrecorded",
    "inbox_discard",
    "inbox_list",
    "inbox_open",
    "inbox_report",
    "inbox_save",
]

INBOX_SCAN_ENTRY_LIMIT: Final = 1_000  # directory entries per scan; not measured
INBOX_REPORT_MAX_BYTES: Final = GIB  # hashing budget of one report
_ID_RE: Final = re.compile(r"[0-9a-f]{32}", re.ASCII)
_FILE_RE: Final = re.compile(r"([0-9a-f]{32})\.(upload|part)", re.ASCII)


class InboxId(str):
    """32 lowercase hex characters, carrying no user-derived text."""

    __slots__ = ()

    def __new__(cls, value: str) -> InboxId:
        if not isinstance(value, str) or _ID_RE.fullmatch(value) is None:
            raise InvalidInboxId()
        return super().__new__(cls, value)


class InboxSaveUnrecorded(IngestStorageError):
    """A complete upload may remain with no ``inbox.saved`` event. ``recovery_id`` names it.

    Do not log or widely expose ``recovery_id``: it is the only handle to a client file. It is
    deliberately absent from ``str``, ``repr`` and ``args``.
    """

    message = "an upload was stored but could not be recorded"

    def __init__(self, recovery_id: InboxId) -> None:
        super().__init__()
        self._recovery_id = recovery_id

    @property
    def recovery_id(self) -> InboxId:
        return self._recovery_id


@dataclass(frozen=True, slots=True)
class InboxEntry:
    inbox_id: InboxId
    size_bytes: int
    age_s: int
    state: str  # pending | partial; a report adds abandoned | redundant


@dataclass(frozen=True, slots=True)
class InboxListing:
    entries: tuple[InboxEntry, ...]
    truncated: bool
    unrecognised_entries: int


@dataclass(frozen=True, slots=True)
class InboxReport:
    entries: tuple[InboxEntry, ...]
    truncated: bool
    truncation: tuple[str, ...]  # subset of ("scan_limit", "byte_budget")
    unclassified: int
    unrecognised_entries: int


@dataclass(frozen=True, slots=True)
class _File:
    inbox_id: InboxId
    suffix: str
    size: int
    age_s: int

    @property
    def name(self) -> str:
        return f"{self.inbox_id}.{self.suffix}"


@dataclass(frozen=True, slots=True)
class _Scan:
    files: tuple[_File, ...]  # sorted by id
    unrecognised: int
    truncated: bool


def _scan(inbox: GuardedDir) -> _Scan:
    files: list[_File] = []
    unrecognised = 0
    truncated = False
    now = time.time()
    with closing(inbox.scan()) as names:
        for index, name in enumerate(names):
            if index >= INBOX_SCAN_ENTRY_LIMIT:
                truncated = True
                break
            match = _FILE_RE.fullmatch(name)
            info = None
            if match is not None:
                try:
                    info = inbox.regular_file(name)
                except IngestStorageError:  # link or other non-plain entry: never opened
                    info = None
                else:
                    if info is None:
                        continue  # removed while scanning
            if match is None or info is None:
                unrecognised += 1
                continue
            age = max(0, int(now - info.st_mtime))
            files.append(_File(InboxId(match[1]), match[2], info.st_size, age))
    files.sort(key=lambda f: (f.inbox_id, f.suffix))
    return _Scan(tuple(files), unrecognised, truncated)


def _reference(inbox_id: str) -> str:
    return hashlib.sha256(("articlaw-inbox-ref-v1\n" + inbox_id).encode("ascii")).hexdigest()


def _append(audit: AuditLog, action: str, hashes: dict[str, str]) -> None:
    audit.append(
        {
            "actor": "system",
            "action": action,
            "job_id": None,
            "object_hashes": hashes,
            "outcome": "ok",
        }
    )


def _admit(scan: _Scan, config: IngestConfig, *, after_write: bool) -> None:
    """Before a write the new file is not there yet, so reaching a limit already refuses it."""
    if scan.truncated:
        raise InboxFull(
            f"the inbox scan bound was reached ({scan.unrecognised} unrecognised entries)"
        )
    policy = config.inbox
    spare = 1 if after_write else 0
    count = len(scan.files)
    total = sum(f.size for f in scan.files)
    if count >= policy.max_pending + spare or total >= policy.max_total_bytes + spare:
        raise InboxFull()


def inbox_save(config: IngestConfig, source: BinaryIO, audit: AuditLog) -> InboxId:
    """Park a received file. Raises ``InboxFull`` without evicting anything."""
    try:
        made: list[bool] = []
        with guarded_dir(config.workspace_root, "inbox", create=True, created=made) as chain:
            root, inbox = chain
            _admit(_scan(inbox), config, after_write=False)
            inbox_id = InboxId(secrets.token_hex(16))
            part, upload = f"{inbox_id}.part", f"{inbox_id}.upload"
            kept = False
            try:
                with inbox.create(part) as handle:
                    sha, _ = copy_and_hash(source, handle, config.limits.max_bytes)
                inbox.publish(part, inbox, upload)
                _admit(_scan(inbox), config, after_write=True)
                inbox.fsync()
                if made[0]:
                    root.fsync()
                kept = True
            finally:
                if not kept:
                    for name in (part, upload):
                        with suppress(OSError):
                            inbox.unlink(name)
            try:
                _append(audit, "inbox.saved", {"inbox_ref": _reference(inbox_id), "content": sha})
            except Exception:
                try:
                    inbox.unlink(upload)
                except OSError:
                    raise InboxSaveUnrecorded(inbox_id) from None
                raise IngestStorageError() from None
    except OSError:
        raise IngestStorageError() from None
    return inbox_id


def inbox_open(config: IngestConfig, inbox_id: InboxId) -> BinaryIO:
    """A read-only stream of a completed upload."""
    checked = InboxId(inbox_id)
    try:
        with guarded_dir(config.workspace_root, "inbox") as chain:
            return chain[-1].open_read(f"{checked}.upload")
    except FileNotFoundError:
        raise InboxNotFound() from None
    except OSError:
        raise IngestStorageError() from None


def inbox_discard(config: IngestConfig, inbox_id: InboxId, audit: AuditLog) -> bool:
    """Remove the file or files of this one id. ``False`` if there was nothing (idempotent)."""
    checked = InboxId(inbox_id)
    removed = False
    try:
        with guarded_dir(config.workspace_root, "inbox") as chain:
            inbox = chain[-1]
            names = [f"{checked}.upload", f"{checked}.part"]
            # Refuse links and other non-plain entries before removing anything.
            present = [name for name in names if inbox.regular_file(name) is not None]
            for name in present:
                inbox.unlink(name)
                removed = True
            if removed:
                inbox.fsync()
    except FileNotFoundError:
        if not removed:
            return False
    except OSError:
        raise IngestStorageError() from None
    if removed:
        try:
            _append(audit, "inbox.discarded", {"inbox_ref": _reference(checked)})
        except Exception:
            raise IngestStorageError() from None
    return removed


def _entry(file: _File, config: IngestConfig) -> InboxEntry:
    partial = file.suffix == "part" and file.age_s >= config.inbox.partial_after_s
    return InboxEntry(file.inbox_id, file.size, file.age_s, "partial" if partial else "pending")


def inbox_list(config: IngestConfig) -> InboxListing:
    """Ids, sizes, ages and states. Read-only and not audited."""
    try:
        with guarded_dir(config.workspace_root, "inbox") as chain:
            scan = _scan(chain[-1])
    except FileNotFoundError:
        return InboxListing((), False, 0)
    except OSError:
        raise IngestStorageError() from None
    entries = tuple(_entry(f, config) for f in scan.files)
    return InboxListing(entries, scan.truncated, scan.unrecognised)


def inbox_report(config: IngestConfig, store: JobStore) -> InboxReport:
    """Classify uploads by hashing them, within a byte budget. Read-only and not audited."""
    try:
        with guarded_dir(config.workspace_root, "inbox") as chain:
            inbox = chain[-1]
            scan = _scan(inbox)
            recorded = store.input_hashes()
            entries: list[InboxEntry] = []
            used = 0
            over_budget = False
            for file in scan.files:
                if file.suffix == "part":
                    entries.append(_entry(file, config))
                    continue
                if used + file.size > INBOX_REPORT_MAX_BYTES:
                    over_budget = True
                    break
                used += file.size
                digest = hashlib.sha256()
                left = file.size  # never read more than was budgeted
                with inbox.open_read(file.name) as handle:
                    while left and (chunk := handle.read(min(left, 1024 * 1024))):
                        digest.update(chunk)
                        left -= len(chunk)
                if digest.hexdigest() in recorded:
                    state = "redundant"
                elif file.age_s >= config.inbox.abandoned_after_s:
                    state = "abandoned"
                else:
                    state = "pending"
                entries.append(InboxEntry(file.inbox_id, file.size, file.age_s, state))
    except FileNotFoundError:
        return InboxReport((), False, (), 0, 0)
    except OSError:
        raise IngestStorageError() from None
    reasons = tuple(
        name for name, hit in (("scan_limit", scan.truncated), ("byte_budget", over_budget)) if hit
    )
    unclassified = len(scan.files) - len(entries)
    return InboxReport(tuple(entries), bool(reasons), reasons, unclassified, scan.unrecognised)
