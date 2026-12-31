"""SQLite job store with an audit-first, crash-consistent writer (T-006A). R3 tier.

Design record: docs/design/T-006-job-store-design.md (sections 4 to 8). This module has no worker,
no lock, no thread and no clock of its own: the clock and fault hooks are injected, and worker
exclusion (T-006B) is outside the database.

The problem it solves
---------------------
The job database and the audit log (core/audit.py) are two files with no shared transaction
(D-018). Every state change is therefore written audit-first in three phases:

1. ``BEGIN IMMEDIATE``: insert a ``pending_ops`` row (random ``intent``, current head as ``base``).
2. ``BEGIN IMMEDIATE``: re-read the head (if it moved, delete the pending row and retry), look up
   the idempotency key, run the T-003 state machine, append the audit event, write the rows,
   delete the pending row, ``COMMIT``.
3. ``BEGIN IMMEDIATE``: append ``job.store.committed`` (once) and set ``conf_state = 1``.

A crash between the audit append and the commit leaves an ``ok`` audit event with no row.
``reconcile`` marks such an event aborted ONLY with positive evidence that it never committed,
and otherwise fails closed with ``DatabaseBehindAudit`` (for example after a restore of an older
database). Lock order everywhere: the SQLite write lock first, the audit lock second.

Privacy: raw idempotency keys are never stored, audited or logged (only domain-separated SHA-256
values); reasons are a closed enumeration (the audit carries only a hash of the code); there is no
free text. Error messages never echo keys, reasons or content.

Approval: there is NO production path to APPROVED. ``advance_stage`` takes a worker stage, and the
stage table has no entry for APPROVED. Real authenticated approval belongs to the review
interface task (T-014); tests approve through ``tests/support/simulated_human.py``.

Known limitations: actors are unauthenticated labels; one ``JobStore`` instance is not
thread-safe (use one per thread or process); every audit append verifies the whole chain (O(size),
by design of core/audit.py).
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import secrets
import sqlite3
import stat
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from typing import Final, Protocol

from core.audit import GENESIS_HASH, AuditEntry, AuditLog, AuditSnapshot, canonical_bytes
from core.ingest.errors import IngestStorageError
from core.ingest.paths import check_staged_file
from core.migrations import MIGRATIONS, apply_migrations
from core.policy import Sensitivity
from core.state_machine import (
    IdempotencyConflict,
    IllegalTransition,
    JobRecord,
    JobState,
    StateMachineError,
    retry_target,
    transition,
)

__all__ = [
    "WorkerRunning",
    "WorkerExclusion",
    "StoreStatus",
    "MaintenanceRefused",
    "MaintenanceMode",
    "ConfirmationPending",
    "ConcurrentModification",
    "ACTORS",
    "DatabaseBehindAudit",
    "ExtractionNotFound",
    "ExtractionView",
    "IdempotencyConflict",
    "InputNotFound",
    "InputRecord",
    "InputView",
    "InvalidJobRequest",
    "OcrFailureRecord",
    "JobNotFound",
    "JobReason",
    "JobStore",
    "JobStoreCorruptError",
    "JobStoreError",
    "JobView",
    "PageCommit",
    "PayloadCommit",
    "ReconcileResult",
    "Stage",
    "StaleBase",
    "TransitionView",
    "guard_db_path",
]

ACTORS: Final = frozenset({"worker", "owner", "system"})
MAX_ATTEMPTS: Final = 8
_KEY_RE: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:\-]{0,127}", re.ASCII)
_JOB_ID_RE: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9_\-]{0,63}", re.ASCII)
_HASH_RE: Final = re.compile(r"[0-9a-f]{64}", re.ASCII)
_HOOK_POINTS: Final = frozenset(
    {
        "after_phase1",
        "after_audit_append",
        "before_commit",
        "after_commit",
        "after_confirm_append",
    }
)


class JobStoreError(Exception):
    """Base class for job store errors. Messages never echo keys, reasons or content."""


class InvalidJobRequest(JobStoreError, ValueError):
    """Malformed job id, key, actor, reason or stage."""


class JobNotFound(JobStoreError):
    """No such job."""


class InputNotFound(JobStoreError):
    """The job has no recorded input."""


class InputUnavailable(JobStoreError):
    """The input is recorded but its staged file is missing or no longer matches the record.
    ``ingest_pdf`` with the same bytes republishes it."""


class MaintenanceMode(JobStoreError):
    """Maintenance is active: nothing may be written until it is exited."""


class MaintenanceRefused(JobStoreError):
    """Maintenance cannot be entered or exited in the current state."""


class WorkerRunning(MaintenanceRefused):
    """The worker lock is held, so a worker is running."""


class WorkerExclusion(Protocol):
    """The single-worker lock, as maintenance needs it (T-006B)."""

    def acquire(self) -> bool:
        """Take the lock without waiting; False when someone else holds it."""

    def release(self) -> None: ...


@dataclass(frozen=True, slots=True)
class StoreStatus:
    """Read-only counts and hashes. No document content."""

    schema_version: int
    head: str
    pending_operations: int
    unconfirmed_rows: int
    maintenance_active: bool
    worker_lock_held: bool | None  # best effort; None when no lock was given


class StaleBase(JobStoreError):
    """Another writer committed between phase 1 and phase 2. Retryable."""


class ConcurrentModification(JobStoreError):
    """The base the caller read changed before commit; the caller must re-read and retry."""


class JobStoreCorruptError(JobStoreError):
    """A row, an audit event or their relationship is invalid. Fatal; nothing is repaired."""


class ExtractionNotFound(JobStoreError):
    """The job has no complete, hash-verified extraction payload (for example a failed job)."""


class ConfirmationPending(JobStoreError):
    """The transition COMMITTED, but its confirmation step could not run (for example the database
    was busy). Nothing is lost or duplicated: call the same operation again with the SAME key; it
    is replayed, not repeated, and completes the confirmation. ``reconcile()`` also completes it."""


class DatabaseBehindAudit(JobStoreCorruptError):
    """The audit log proves commits that this database does not hold (for example a restore of an
    older database). Fatal: the operator runbook in the design record applies."""


class Stage(Enum):
    INGEST = "ingest"
    EXTRACT = "extract"
    VERIFY = "verify"
    REVIEW_READY = "review_ready"
    EXPORT = "export"


S = JobState
# A worker stage is a transition pair. There is deliberately no stage that produces APPROVED.
_STAGE_PAIRS: Final = {
    Stage.INGEST: (S.CREATED, S.INGESTED),
    Stage.EXTRACT: (S.INGESTED, S.EXTRACTED),
    Stage.VERIFY: (S.EXTRACTED, S.VERIFIED),
    Stage.REVIEW_READY: (S.VERIFIED, S.NEEDS_REVIEW),
    Stage.EXPORT: (S.APPROVED, S.EXPORTED),
}
_CHECKPOINT_BY_PAIR: Final = {pair: stage.value for stage, pair in _STAGE_PAIRS.items()}


class JobReason(Enum):
    STAGE_ERROR = "stage_error"
    WORKER_INTERRUPTED = "worker_interrupted"
    RETRY_REQUESTED = "retry_requested"
    CANCELLED_BY_OWNER = "cancelled_by_owner"
    CANCELLED_BY_SYSTEM = "cancelled_by_system"


@dataclass(frozen=True, slots=True)
class JobView:
    job_id: str
    state: JobState
    retries: int
    transitions: int  # number of committed transitions (the next one is transitions + 1)


@dataclass(frozen=True, slots=True)
class TransitionView:
    n: int
    from_state: JobState | None
    to_state: JobState
    reason: JobReason | None
    actor: str
    confirmed: bool


@dataclass(frozen=True, slots=True)
class ReconcileResult:
    aborted: int  # unmatched events marked aborted (with positive evidence)
    confirmed: int  # rows whose commit confirmation was completed
    pending_removed: int


# ------------------------------------------------------------------ job input (T-008)

SENSITIVITY: Final = Sensitivity.CLIENT_CONFIDENTIAL.value
LAYOUT_VERSION: Final = 1
MAX_INPUT_BYTES: Final = 262_144_000
MAX_INPUT_PAGES: Final = 1000
_ENCRYPTIONS: Final = frozenset({"none", "rc4-40", "rc4-128", "aes-128", "aes-256"})
_REJECT_CODE_RE: Final = re.compile(r"[a-z][a-z0-9_]{0,47}", re.ASCII)


@dataclass(frozen=True, slots=True)
class InputRecord:
    """Facts about a staged input. No name, path or password; sensitivity is not a parameter."""

    input_sha256: str
    size_bytes: int
    page_count: int
    encryption: str  # none | rc4-40 | rc4-128 | aes-128 | aes-256

    def __post_init__(self) -> None:
        if not isinstance(self.input_sha256, str) or _HASH_RE.fullmatch(self.input_sha256) is None:
            raise InvalidJobRequest("invalid input hash")
        if type(self.size_bytes) is not int or not 1 <= self.size_bytes <= MAX_INPUT_BYTES:
            raise InvalidJobRequest("invalid input size")
        if type(self.page_count) is not int or not 1 <= self.page_count <= MAX_INPUT_PAGES:
            raise InvalidJobRequest("invalid page count")
        if self.encryption not in _ENCRYPTIONS:
            raise InvalidJobRequest("invalid encryption label")

    @property
    def encrypted(self) -> bool:
        return self.encryption != "none"


@dataclass(frozen=True, slots=True)
class InputView:
    """A job input, returned only after verification against the audit log."""

    job_id: str
    input_sha256: str
    size_bytes: int
    page_count: int
    encrypted: bool
    encryption: str
    sensitivity: str


@dataclass(frozen=True, slots=True)
class PageCommit:
    """One complete page decision for an atomic extraction commit.

    Page dimensions and rotation are the values the extractor reported for that page. A
    failure commit uses ``UNUSABLE`` for every page; its dimensions are not meaningful and
    the supervisor supplies a coarse positive placeholder.
    """

    page: int
    decision: str
    reason_code: str
    page_width: float
    page_height: float
    rotation: int

    def __post_init__(self) -> None:
        if type(self.page) is not int or not 1 <= self.page <= 1000:
            raise InvalidJobRequest("invalid page number")
        if self.decision not in ("NATIVE", "OCR", "UNUSABLE"):
            raise InvalidJobRequest("invalid page decision")
        if not isinstance(self.reason_code, str) or not self.reason_code.strip():
            raise InvalidJobRequest("page reason code must not be empty")
        if (
            type(self.page_width) not in (int, float)
            or not math.isfinite(float(self.page_width))
            or float(self.page_width) <= 0
        ):
            raise InvalidJobRequest("page width must be a positive finite number")
        if (
            type(self.page_height) not in (int, float)
            or not math.isfinite(float(self.page_height))
            or float(self.page_height) <= 0
        ):
            raise InvalidJobRequest("page height must be a positive finite number")
        if type(self.rotation) is not int or self.rotation not in (0, 90, 180, 270):
            raise InvalidJobRequest("invalid page rotation")


@dataclass(frozen=True, slots=True)
class PayloadCommit:
    """A complete extraction payload and its SHA-256, for an atomic commit."""

    input_sha256: str
    page_count: int
    payload_sha256: str
    payload: bytes

    def __post_init__(self) -> None:
        if not isinstance(self.input_sha256, str) or _HASH_RE.fullmatch(self.input_sha256) is None:
            raise InvalidJobRequest("invalid input hash")
        if type(self.page_count) is not int or not 1 <= self.page_count <= 1000:
            raise InvalidJobRequest("invalid payload page count")
        if (
            not isinstance(self.payload_sha256, str)
            or _HASH_RE.fullmatch(self.payload_sha256) is None
        ):
            raise InvalidJobRequest("invalid payload hash")
        if not isinstance(self.payload, (bytes, bytearray)) or not self.payload:
            raise InvalidJobRequest("payload must be non-empty bytes")
        if hashlib.sha256(bytes(self.payload)).hexdigest() != self.payload_sha256:
            raise InvalidJobRequest("payload hash does not match payload bytes")


@dataclass(frozen=True, slots=True)
class OcrFailureRecord:
    """A durable OCR failure: page/engine/reason plus the install hint and availability.

    Deliberately excludes the failure detail, which can contain document text or a password.
    """

    job_id: str
    payload_sha256: str
    page_number: int | None
    reason_code: str
    engine_id: str | None
    install_hint: str | None
    availability: str | None
    created_at: str

    def __post_init__(self) -> None:
        if _JOB_ID_RE.fullmatch(self.job_id) is None:
            raise InvalidJobRequest("invalid job id")
        if _HASH_RE.fullmatch(self.payload_sha256) is None:
            raise InvalidJobRequest("invalid payload hash")
        if self.page_number is not None and (
            type(self.page_number) is not int or not 1 <= self.page_number <= 1000
        ):
            raise InvalidJobRequest("invalid OCR failure page number")
        if not isinstance(self.reason_code, str) or not 1 <= len(self.reason_code) <= 128:
            raise InvalidJobRequest("invalid OCR failure reason")
        if self.engine_id is not None and (
            not isinstance(self.engine_id, str) or not 1 <= len(self.engine_id) <= 128
        ):
            raise InvalidJobRequest("invalid OCR failure engine id")
        if self.install_hint is not None and (
            not isinstance(self.install_hint, str) or not 1 <= len(self.install_hint) <= 1024
        ):
            raise InvalidJobRequest("invalid OCR failure install hint")
        if self.availability is not None and self.availability not in (
            "INSTALLED",
            "MODEL_MISSING",
            "NOT_INSTALLED",
            "UNSUPPORTED",
        ):
            raise InvalidJobRequest("invalid OCR failure availability")
        if not isinstance(self.created_at, str) or not self.created_at:
            raise InvalidJobRequest("invalid OCR failure timestamp")


@dataclass(frozen=True, slots=True)
class ExtractionView:
    """A read-verified extraction: page decisions plus the payload bytes and hash."""

    job_id: str
    input_sha256: str
    page_count: int
    pages: tuple[PageCommit, ...]
    payload: bytes
    payload_sha256: str


_INPUT_COLUMNS: Final = (
    "job_id, input_sha256, size_bytes, page_count, encrypted, encryption, sensitivity,"
    " layout_version, commitment"
)


# ------------------------------------------------------------------ hashing (domain separated)


def _digest(domain: str, *parts: str) -> str:
    data = ("articlaw-" + domain + "-v1\n" + "\n".join(parts)).encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def _commitment(record: InputRecord) -> str:
    return _digest(
        "input",
        record.input_sha256,
        str(record.size_bytes),
        str(record.page_count),
        "1" if record.encrypted else "0",
        record.encryption,
        SENSITIVITY,
        str(LAYOUT_VERSION),
    )


def _checked_input(row: tuple[object, ...]) -> tuple[InputRecord, str]:
    """Rebuild and re-check a ``job_inputs`` row. The result is trusted only once its commitment
    also matches the audit event (``_check_row_against_audit``)."""
    _, sha, size, pages, encrypted, encryption, sensitivity, layout, stored = row
    try:
        record = InputRecord(sha, size, pages, encryption)  # type: ignore[arg-type]
    except (InvalidJobRequest, TypeError) as exc:
        raise JobStoreCorruptError("a job input row is invalid") from exc
    if (
        sensitivity != SENSITIVITY
        or layout != LAYOUT_VERSION
        or encrypted != int(record.encrypted)
        or stored != _commitment(record)
    ):
        raise JobStoreCorruptError("a job input row is invalid")
    return record, str(stored)


def _is_ingest_row(row: _Row) -> bool:
    return row.from_state == JobState.CREATED.value and row.to_state == JobState.INGESTED.value


def _check_inputs_have_ingest(rows: list[_Row], inputs: dict[str, str]) -> None:
    if not set(inputs) <= {r.job_id for r in rows if _is_ingest_row(r)}:
        raise JobStoreCorruptError("a job input has no ingest transition")


def _idem(job_id: str, raw_key: str) -> str:
    return _digest("idem", job_id, raw_key)


def _request(job_id: str, target: JobState, reason: JobReason | None, actor: str) -> str:
    return _digest("req", job_id, target.value, reason.value if reason else "", actor)


def _reason_hash(reason: JobReason) -> str:
    return _digest("rsn", reason.value)


def _job_id_for_create(raw_key: str) -> str:
    return "j" + _digest("jobid", raw_key)[:31]


def _kind_hash(kind: str) -> str:
    return _digest("akind", kind)


def _timestamp(moment: datetime) -> str:
    if moment.tzinfo is None:
        raise InvalidJobRequest("clock must return an aware datetime")
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _check_key(raw_key: object) -> str:
    if not isinstance(raw_key, str) or _KEY_RE.fullmatch(raw_key) is None:
        raise InvalidJobRequest("idempotency key must be 1 to 128 characters of [A-Za-z0-9._:-]")
    return raw_key


def _check_actor(actor: object) -> str:
    if not isinstance(actor, str) or actor not in ACTORS:
        raise InvalidJobRequest("actor must be worker, owner or system")
    return actor


def _check_job_id(job_id: object) -> str:
    if not isinstance(job_id, str) or _JOB_ID_RE.fullmatch(job_id) is None:
        raise InvalidJobRequest("invalid job id")
    return job_id


_EVENT_KEYS_WITH_REASON: Final = {"idem", "request", "lastc", "intent", "rsn"}


def _is_job_event(entry: AuditEntry) -> bool:
    """A transition event (not a marker): ``job.created`` or ``job.transition.<state>``."""
    return entry.action == "job.created" or (
        entry.action.startswith("job.transition.") and entry.action != "job.transition.aborted"
    )


def _check_marker(entry: AuditEntry, key: str, outcome: str) -> None:
    """Shape of ``job.store.committed`` / ``job.transition.aborted``: system actor, exact hashes."""
    if (
        set(entry.object_hashes) != {key}
        or entry.actor != "system"
        or entry.outcome != outcome
        or entry.job_id is None
    ):
        raise JobStoreCorruptError("a marker event is malformed")


def _check_row_against_audit(
    r: _Row, by_seq: dict[int, AuditEntry], inputs: dict[str, str]
) -> None:
    """A committed row is trusted only if the audit log holds the exact event that authorised it.

    The audit chain is the trust anchor: the event must exist at ``audit_seq`` with the row's hash,
    action, actor, job, outcome and the row's idempotency, request, base and intent hashes.
    ``inputs`` maps job ids to input commitments: the CREATED to INGESTED event of a job carries
    ``inp`` exactly when that job has an input row, so neither side can be added or removed alone.
    """
    event = by_seq.get(r.audit_seq)
    if event is None or event.entry_hash != r.audit_entry_hash:
        raise JobStoreCorruptError("a committed row has no matching audit event")
    try:
        action = _action_for(r.n, JobState(r.to_state))
        expected = {"idem": r.idem, "request": r.request, "lastc": r.base, "intent": r.intent}
        if r.reason is not None:
            expected["rsn"] = _reason_hash(JobReason(r.reason))
        if r.pages_sha256 is not None:
            expected["pages"] = r.pages_sha256
        if r.payload_sha256 is not None:
            expected["payload"] = r.payload_sha256
        if _is_ingest_row(r) and r.job_id in inputs:
            expected["inp"] = inputs[r.job_id]
        extra = {key: value for key, value in event.object_hashes.items() if key not in expected}
        if r.from_state == "EXTRACTED" and r.to_state == "FAILED" and set(extra) <= {"ocr_failure"}:
            # The OCR failure record is bound to the transition by an audit hash. The
            # transition row has no column for it, so the audit event is the binding.
            expected.update(extra)
    except ValueError as exc:
        raise JobStoreCorruptError("a committed row is invalid") from exc
    if (
        event.action != action
        or event.actor != r.actor
        or event.job_id != r.job_id
        or event.outcome != "ok"
        or dict(event.object_hashes) != expected
    ):
        raise JobStoreCorruptError("a committed row does not match its audit event")


def _action_for(n: int, to_state: JobState) -> str:
    return "job.created" if n == 1 else "job.transition." + to_state.value.lower()


@dataclass(frozen=True, slots=True)
class _Row:
    job_id: str
    n: int
    from_state: str | None
    to_state: str
    reason: str | None
    actor: str
    idem: str
    request: str
    base: str
    intent: str
    audit_seq: int
    audit_entry_hash: str
    conf_state: int
    pages_sha256: str | None
    payload_sha256: str | None


@dataclass(frozen=True, slots=True)
class _Plan:
    unmatched: tuple[AuditEntry, ...]
    resolved_intents: tuple[str, ...]
    stale_pending: tuple[str, ...] = ()


_ROW_COLUMNS: Final = (
    "job_id, n, from_state, to_state, reason, actor, idem, request, base, intent,"
    " audit_seq, audit_entry_hash, conf_state, pages_sha256, payload_sha256"
)


class _DeadConnection:
    """Stands in for a discarded connection: every use fails with a clear error."""

    in_transaction = False

    def execute(self, *args: object, **kwargs: object) -> sqlite3.Cursor:
        raise JobStoreError("this store was closed after a failed commit: reopen and reconcile")

    def close(self) -> None:
        return None


def guard_db_path(workspace: Path | str, db_path: Path | str) -> Path:
    """Return a database path proven to lie inside ``workspace`` (never created or followed).

    Rejects a workspace that is missing or a symbolic link, ``..`` components, a path outside the
    workspace, a symbolic link at any component (including the database file and its WAL/SHM
    sidecars), a non-regular or hard-linked existing file, and a missing parent directory.
    """
    ws = Path(workspace)
    if ws.is_symlink() or not ws.is_dir():
        raise JobStoreError("workspace must be an existing directory and not a symbolic link")
    root = ws.resolve(strict=True)
    candidate = Path(db_path)
    if ".." in candidate.parts:
        raise JobStoreError("database path must not contain '..'")
    joined = candidate if candidate.is_absolute() else Path(os.path.abspath(ws)) / candidate
    relative: Path | None = None
    for base in (Path(os.path.abspath(ws)), root):
        try:
            relative = joined.relative_to(base)
            break
        except ValueError:
            continue
    if relative is None or not relative.parts:
        raise JobStoreError("database path must be inside the workspace")
    current = root
    for part in relative.parts[:-1]:
        current = current / part
        if current.is_symlink():
            raise JobStoreError("database path must not pass through a symbolic link")
        if not current.is_dir():
            raise JobStoreError("database directory does not exist")
    final = current / relative.parts[-1]
    for path in (final, final.with_name(final.name + "-wal"), final.with_name(final.name + "-shm")):
        if path.is_symlink():
            raise JobStoreError("database path must not be a symbolic link")
    if final.exists():
        info = final.stat()
        if not stat.S_ISREG(info.st_mode):
            raise JobStoreError("database path is not a regular file")
        if info.st_nlink > 1:
            raise JobStoreError("database path must not be a hard link")
    return final


class JobStore:
    """One handle on the job database plus its audit log. Not thread-safe."""

    def __init__(
        self,
        db_path: Path | str,
        audit: AuditLog,
        *,
        workspace: Path | str,
        clock: Callable[[], datetime] | None = None,
        fault_hook: Callable[[str], None] | None = None,
    ) -> None:
        self._path = guard_db_path(workspace, db_path)
        self._workspace = Path(workspace).resolve(strict=True)  # where staged inputs live
        self._audit = audit
        self._clock = clock or (lambda: datetime.now(UTC))
        self._fault_hook = fault_hook
        self._conn = self._open(self._path)
        self._verify_opened(workspace, db_path)
        try:
            # The canonical registry is the only schema source. There is no constructor parameter
            # for it; tests that need another registry patch ``core.job_store.MIGRATIONS``.
            apply_migrations(self._conn, MIGRATIONS, now=_timestamp(self._clock()))
        except BaseException:
            self._conn.close()  # never leave a connection open when initialisation fails
            raise

    # ------------------------------------------------------------------ connection

    def _verify_opened(self, workspace: Path | str, db_path: Path | str) -> None:
        """Re-check the path after SQLite opened it by name (narrows the check-then-open race).

        The file SQLite holds must be the file the guard approved, and the guard must still pass.
        """
        try:
            current = guard_db_path(workspace, db_path)
            approved = self._identity
            now = os.stat(current)
            if current != self._path or (now.st_dev, now.st_ino) != approved:
                raise JobStoreError("database path changed while it was being opened")
        except BaseException:
            self._conn.close()
            raise

    def _open(self, path: Path) -> sqlite3.Connection:
        # `path` was validated by guard_db_path. O_NOFOLLOW protects the final component only;
        # parent components are re-verified after the connection opens (see _verify_opened).
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(path, flags, 0o600)  # created private (0600) where honoured
        try:
            info = os.fstat(fd)
            self._identity = (info.st_dev, info.st_ino)
            if os.name != "nt" and stat.S_IMODE(info.st_mode) & 0o077:
                os.fchmod(fd, 0o600)
        finally:
            os.close(fd)
        conn = sqlite3.connect(path, isolation_level=None, timeout=5.0)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=FULL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> JobStore:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    @contextmanager
    def _txn(self, *, write: bool = True) -> Iterator[None]:
        self._conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        try:
            yield
        except BaseException:
            try:
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
            except sqlite3.Error:
                self._discard_connection()
            raise
        try:
            self._conn.execute("COMMIT")
        except sqlite3.Error as exc:
            # The outcome of a failed COMMIT is uncertain, so this handle is never reused. A new
            # JobStore on the same files decides what happened by reconciling against the audit log.
            self._discard_connection()
            raise JobStoreError(
                "commit failed; this store is closed: reopen and reconcile"
            ) from exc

    @contextmanager
    def _read_txn(self) -> Iterator[None]:
        """One consistent SQLite snapshot for a read. Joins an open transaction if there is one.

        WAL readers never block writers, so this adds no lock-order edge: the audit read lock is
        only ever taken while holding either this snapshot or the write lock, never the reverse.
        """
        if self._conn.in_transaction:
            yield
        else:
            with self._txn(write=False):
                yield

    def _trusted_state(self, job_id: str) -> tuple[JobRecord, int]:
        """The job's state, returned only after its whole history is proven against the audit log.

        The jobs row, the transitions and the audit check all come from one snapshot, so the
        state a caller acts on is the state that was validated (no gap between check and read).
        """
        with self._read_txn():
            known = self._conn.execute(
                "SELECT 1 FROM jobs WHERE job_id = ? UNION ALL"
                " SELECT 1 FROM job_transitions WHERE job_id = ? LIMIT 1",
                (job_id, job_id),
            ).fetchone()
            if known is None:
                raise JobNotFound("no such job")
            self._validate_job(job_id)
            return self._load(job_id)

    def _discard_connection(self) -> None:
        """Roll back if possible, close, and make every later use of this handle fail."""
        conn = self._conn
        self._conn = _DeadConnection()  # type: ignore[assignment]
        with suppress(sqlite3.Error):
            if conn.in_transaction:
                conn.execute("ROLLBACK")
        with suppress(sqlite3.Error):
            conn.close()

    def _fault(self, point: str) -> None:
        if self._fault_hook is not None:
            if point not in _HOOK_POINTS:
                raise AssertionError("unknown fault point")  # noqa: S101
            self._fault_hook(point)

    def _now(self) -> str:
        return _timestamp(self._clock())

    def _maintenance_check(self) -> None:
        """Step 2 of the writer order: inside the write lock, refuse during maintenance."""
        if self.maintenance_active():
            raise MaintenanceMode("maintenance is active")

    # ------------------------------------------------------------------ maintenance

    def maintenance_active(self) -> bool:
        return self._conn.execute("SELECT 1 FROM maintenance").fetchone() is not None

    def _count(self, sql: str) -> int:
        return int(self._conn.execute(sql).fetchone()[0])

    def enter_maintenance(self, lock: WorkerExclusion) -> None:
        """Block every write. Needs the worker lock and no unfinished operation."""
        if not lock.acquire():
            raise WorkerRunning("a worker is running")
        try:
            with self._txn():
                if self.maintenance_active():
                    raise MaintenanceRefused("maintenance is already active")
                if self._count("SELECT COUNT(*) FROM pending_ops") or self._count(
                    "SELECT COUNT(*) FROM job_transitions WHERE conf_state = 0"
                ):
                    raise MaintenanceRefused("unfinished operations: reconcile first")
                self._conn.execute(
                    "INSERT INTO maintenance (id, entered_at) VALUES (1, ?)", (self._now(),)
                )
        finally:
            lock.release()

    def exit_maintenance(self) -> None:
        """The one write allowed during maintenance. Touches no job data, audits nothing."""
        with self._txn():
            if not self.maintenance_active():
                raise MaintenanceRefused("maintenance is not active")
            self._conn.execute("DELETE FROM maintenance")

    def status(self, lock: WorkerExclusion | None = None) -> StoreStatus:
        held: bool | None = None
        if lock is not None:
            held = not lock.acquire()
            if not held:
                lock.release()
        with self._read_txn():
            return StoreStatus(
                schema_version=self._count("SELECT MAX(version) FROM schema_migrations"),
                head=self.head(),
                pending_operations=self._count("SELECT COUNT(*) FROM pending_ops"),
                unconfirmed_rows=self._count(
                    "SELECT COUNT(*) FROM job_transitions WHERE conf_state = 0"
                ),
                maintenance_active=self.maintenance_active(),
                worker_lock_held=held,
            )

    # ------------------------------------------------------------------ reads

    def head(self) -> str:
        row = self._conn.execute(
            "SELECT audit_entry_hash FROM job_transitions ORDER BY audit_seq DESC LIMIT 1"
        ).fetchone()
        return GENESIS_HASH if row is None else str(row[0])

    def get_job(self, job_id: str) -> JobView:
        """The job's state, validated against the audit log. Corrupt state is never returned."""
        _check_job_id(job_id)
        record, n = self._trusted_state(job_id)
        return JobView(job_id, record.state, record.retries, n)

    @property
    def workspace(self) -> Path:
        return self._workspace

    def get_input(self, job_id: str) -> InputView:
        """The job's usable input: the record is verified against the audit log and the staged
        file against the record. Raises if either is absent or tampered."""
        view = self._recorded_input(job_id)
        try:
            check_staged_file(self._workspace, job_id, view.input_sha256, view.size_bytes)
        except IngestStorageError:
            raise InputUnavailable("the staged input is missing or has changed") from None
        return view

    def _recorded_input(self, job_id: str) -> InputView:
        """The record only, NOT proof of a usable file. For ``ingest_pdf``'s repair path."""
        _check_job_id(job_id)
        with self._read_txn():
            self._trusted_state(job_id)  # proves the input row, when there is one
            row = self._conn.execute(
                f"SELECT {_INPUT_COLUMNS} FROM job_inputs WHERE job_id = ?",  # noqa: S608
                (job_id,),
            ).fetchone()
        if row is None:
            raise InputNotFound("the job has no recorded input")
        record, _ = _checked_input(row)
        return InputView(
            job_id,
            record.input_sha256,
            record.size_bytes,
            record.page_count,
            record.encrypted,
            record.encryption,
            SENSITIVITY,
        )

    def get_extraction(self, job_id: str) -> ExtractionView:
        """Return a complete extraction after verifying the page rows, payload hash and audit chain.

        A failed job has no consumable payload and raises ``ExtractionNotFound``.
        """
        _check_job_id(job_id)
        with self._read_txn():
            self._verify_store_integrity(self._audit.iter_entries())
            job = self._conn.execute(
                "SELECT state FROM jobs WHERE job_id = ?", (job_id,)
            ).fetchone()
            if job is None:
                raise JobNotFound("no such job")
            state = JobState(str(job[0]))
            input_row = self._conn.execute(
                f"SELECT {_INPUT_COLUMNS} FROM job_inputs WHERE job_id = ?",  # noqa: S608
                (job_id,),
            ).fetchone()
            if input_row is None:
                raise InputNotFound("the job has no recorded input")
            record, _ = _checked_input(input_row)
            if state in (S.CREATED, S.INGESTED):
                raise ExtractionNotFound("the job has not been extracted")
            page_rows = self._conn.execute(
                "SELECT page, decision, reason_code, page_width, page_height, rotation"
                " FROM job_pages WHERE job_id = ? ORDER BY page",
                (job_id,),
            ).fetchall()
            payload_row = self._conn.execute(
                "SELECT input_sha256, page_count, payload_sha256, payload"
                " FROM job_payloads WHERE job_id = ?",
                (job_id,),
            ).fetchone()
            pages = tuple(
                PageCommit(
                    int(row[0]),
                    str(row[1]),
                    str(row[2]),
                    float(row[3]),
                    float(row[4]),
                    int(row[5]),
                )
                for row in page_rows
            )
            if state is S.FAILED:
                if payload_row is not None:
                    raise JobStoreCorruptError("a failed job has a payload")
                raise ExtractionNotFound("the job is FAILED and has no extraction payload")
            if payload_row is None:
                raise JobStoreCorruptError("an extracted job has no payload")
            if [page.page for page in pages] != list(range(1, record.page_count + 1)):
                raise JobStoreCorruptError("page rows do not cover the input")
            if any(page.decision == "UNUSABLE" for page in pages):
                raise JobStoreCorruptError("a consumable extraction has an UNUSABLE page")
            if (
                str(payload_row[0]) != record.input_sha256
                or int(payload_row[1]) != record.page_count
            ):
                raise JobStoreCorruptError("payload metadata does not match the input")
            payload = bytes(payload_row[3])
            if hashlib.sha256(payload).hexdigest() != str(payload_row[2]):
                raise JobStoreCorruptError("payload hash does not match stored bytes")
            expected_pages, expected_payload = self._extraction_digests(job_id)
            if expected_pages is None or expected_payload is None:
                raise JobStoreCorruptError(
                    "an extraction has no complete audited page/payload digest"
                )
            if expected_pages != self._pages_sha256(pages):
                raise JobStoreCorruptError("page rows do not match the audited extraction pages")
            if str(payload_row[2]) != expected_payload:
                raise JobStoreCorruptError("payload digest does not match the audited extraction")
            return ExtractionView(
                job_id,
                record.input_sha256,
                record.page_count,
                pages,
                payload,
                str(payload_row[2]),
            )

    def _extraction_digests(self, job_id: str) -> tuple[str | None, str | None]:
        """Return the audited page/payload digests for the latest extraction transition."""
        row = self._conn.execute(
            "SELECT pages_sha256, payload_sha256 FROM job_transitions"
            " WHERE job_id = ? AND (pages_sha256 IS NOT NULL OR payload_sha256 IS NOT NULL)"
            " ORDER BY n DESC LIMIT 1",
            (job_id,),
        ).fetchone()
        if row is None:
            return None, None
        return (
            None if row[0] is None else str(row[0]),
            None if row[1] is None else str(row[1]),
        )

    def extraction_idempotency(self, job_id: str, key: str) -> str | None:
        """Return the idempotency hash if this key is the stored EXTRACTED transition.

        The supervisor uses it to refuse a resume with a different key: an extraction is
        immutable, and a different key must not create a second transition for the same job.
        """
        _check_job_id(job_id)
        _check_key(key)
        idem = _idem(job_id, key)
        row = self._conn.execute(
            "SELECT 1 FROM job_transitions WHERE job_id = ? AND idem = ?"
            " AND to_state = 'EXTRACTED' LIMIT 1",
            (job_id, idem),
        ).fetchone()
        return idem if row is not None else None

    def input_hashes(self) -> frozenset[str]:
        """SHA-256 of every recorded input, after the whole store is verified. Read-only."""
        with self._read_txn():
            self._verify_store_integrity(self._audit.iter_entries())
            rows = self._conn.execute("SELECT input_sha256 FROM job_inputs").fetchall()
        return frozenset(str(r[0]) for r in rows)

    def _load(self, job_id: str) -> tuple[JobRecord, int]:
        row = self._conn.execute(
            "SELECT state, retries, failed_from, last_reason, last_idem, n FROM jobs"
            " WHERE job_id = ?",
            (job_id,),
        ).fetchone()
        if row is None:
            raise JobNotFound("no such job")
        try:
            record = JobRecord(
                state=JobState(row[0]),
                retries=row[1],
                failed_from=None if row[2] is None else JobState(row[2]),
                reason=row[3],
                last_key=row[4],
            )
        except (ValueError, StateMachineError) as exc:
            raise JobStoreCorruptError("a job row is invalid") from exc
        return record, int(row[5])

    def transitions(self, job_id: str) -> tuple[TransitionView, ...]:
        _check_job_id(job_id)
        with self._read_txn():
            self._trusted_state(job_id)  # validated before any history is returned
            rows = self._conn.execute(
                "SELECT n, from_state, to_state, reason, actor, conf_state FROM job_transitions"
                " WHERE job_id = ? ORDER BY n",
                (job_id,),
            ).fetchall()
        try:
            return tuple(
                TransitionView(
                    n=r[0],
                    from_state=None if r[1] is None else JobState(r[1]),
                    to_state=JobState(r[2]),
                    reason=None if r[3] is None else JobReason(r[3]),
                    actor=r[4],
                    confirmed=bool(r[5]),
                )
                for r in rows
            )
        except ValueError as exc:
            raise JobStoreCorruptError("a transition row is invalid") from exc

    def checkpoints(self, job_id: str) -> tuple[tuple[int, str], ...]:
        _check_job_id(job_id)
        with self._read_txn():
            self._trusted_state(job_id)
            rows = self._conn.execute(
                "SELECT transition_n, stage FROM checkpoints WHERE job_id = ?"
                " ORDER BY transition_n",
                (job_id,),
            ).fetchall()
        return tuple((int(r[0]), str(r[1])) for r in rows)

    def _all_rows(self) -> list[_Row]:
        rows = self._conn.execute(
            f"SELECT {_ROW_COLUMNS} FROM job_transitions ORDER BY audit_seq"  # noqa: S608
        ).fetchall()
        return [_Row(*r) for r in rows]

    # ------------------------------------------------------------------ public writers

    def create_job(self, *, key: str, actor: str) -> JobView:
        """Create a job. The job id derives from the key, so replaying the key returns the job."""
        raw = _check_key(key)
        return self._write(_job_id_for_create(raw), raw, None, None, _check_actor(actor))

    def advance_stage(self, job_id: str, stage: Stage, *, key: str, actor: str) -> JobView:
        """Run one worker stage. There is no stage that approves."""
        if not isinstance(stage, Stage):
            raise InvalidJobRequest("stage must be a Stage")
        return self._write(
            _check_job_id(job_id),
            _check_key(key),
            _STAGE_PAIRS[stage][1],
            None,
            _check_actor(actor),
        )

    def ingest_job(self, job_id: str, record: InputRecord, *, key: str, actor: str) -> JobView:
        """Perform CREATED to INGESTED and record the input, atomically and audit-first.

        Replaying the key with the same record returns the job. A different record under the same
        key, or a key already used by ``advance_stage`` (no input), is an ``IdempotencyConflict``.
        """
        if not isinstance(record, InputRecord):
            raise InvalidJobRequest("record must be an InputRecord")
        return self._write(
            _check_job_id(job_id),
            _check_key(key),
            S.INGESTED,
            None,
            _check_actor(actor),
            record,
        )

    def record_ingest_rejection(
        self, job_id: str, *, code: str, actor: str, input_sha256: str | None = None
    ) -> None:
        """Audit a rejected input of an existing job: hashes only, no state change.

        Appended under the SQLite write lock, so it cannot land between an anchor's head read and
        its append. The action is not ``job.*``, so reconciliation ignores it.
        """
        _check_job_id(job_id)
        _check_actor(actor)
        if not isinstance(code, str) or _REJECT_CODE_RE.fullmatch(code) is None:
            raise InvalidJobRequest("invalid rejection code")
        hashes = {"reason": _digest("ingest-reason", code)}
        if input_sha256 is not None:
            if _HASH_RE.fullmatch(input_sha256) is None:
                raise InvalidJobRequest("invalid input hash")
            hashes["input_sha256"] = input_sha256
        with self._txn():
            self._maintenance_check()
            self._trusted_state(job_id)
            self._audit.append(
                {
                    "actor": actor,
                    "action": "ingest.rejected",
                    "job_id": job_id,
                    "object_hashes": hashes,
                    "outcome": "failed",
                }
            )

    def fail_job(self, job_id: str, reason: JobReason, *, key: str, actor: str) -> JobView:
        """Move a job to FAILED with ``stage_error`` or ``worker_interrupted``."""
        if reason not in (JobReason.STAGE_ERROR, JobReason.WORKER_INTERRUPTED):
            raise InvalidJobRequest("not a failure reason")
        return self._write(
            _check_job_id(job_id), _check_key(key), S.FAILED, reason, _check_actor(actor)
        )

    def retry_job(self, job_id: str, *, key: str, actor: str) -> JobView:
        """Leave FAILED for a retryable state, returning to INGESTED when an EXTRACTED
        failure has no committed artifacts (T-003 rules and retry budget apply).

        A FAILED job whose ``failed_from`` is EXTRACTED but which has no committed
        extraction payload must go back to INGESTED, not to EXTRACTED. Re-entering
        EXTRACTED without a payload would present the pipeline with an extraction
        stage that claims to be done while carrying no pages or payload (for
        example an OCR failure after the EXTRACT marker was committed). The
        payload/page check is what distinguishes a genuine EXTRACTED result from
        a stage marker that failed before its result was committed.
        """
        _check_job_id(job_id)
        record, _ = self._trusted_state(job_id)
        if record.state is not S.FAILED or record.failed_from is None:
            raise IllegalTransition("not a legal transition")
        target = retry_target(record.failed_from)
        if target is S.EXTRACTED and not self._has_extraction_artifacts(job_id):
            # No committed payload/pages: the extraction did not succeed. Re-run
            # from INGESTED so the pipeline re-attempts extraction instead of
            # resuming a stage with no result.
            target = S.INGESTED
        return self._write(
            job_id,
            _check_key(key),
            target,
            JobReason.RETRY_REQUESTED,
            _check_actor(actor),
        )

    def _has_extraction_artifacts(self, job_id: str) -> bool:
        """True only when a committed payload and at least one page exist."""
        with self._read_txn():
            payload = self._conn.execute(
                "SELECT 1 FROM job_payloads WHERE job_id = ? LIMIT 1", (job_id,)
            ).fetchone()
            pages = self._conn.execute(
                "SELECT 1 FROM job_pages WHERE job_id = ? LIMIT 1", (job_id,)
            ).fetchone()
        return payload is not None and pages is not None

    def cancel_job(self, job_id: str, *, key: str, reason: JobReason, actor: str) -> JobView:
        """Cancel a job (T-003 legality). Allowed pairs: owner/cancelled_by_owner and
        system or worker/cancelled_by_system."""
        _check_actor(actor)
        if (reason, actor) not in {
            (JobReason.CANCELLED_BY_OWNER, "owner"),
            (JobReason.CANCELLED_BY_SYSTEM, "system"),
            (JobReason.CANCELLED_BY_SYSTEM, "worker"),
        }:
            raise InvalidJobRequest("reason and actor do not match a cancellation")
        return self._write(_check_job_id(job_id), _check_key(key), S.CANCELLED, reason, actor)

    def commit_extraction(
        self,
        job_id: str,
        *,
        key: str,
        actor: str,
        pages: tuple[PageCommit, ...] | list[PageCommit],
        payload: PayloadCommit | None = None,
        reason: JobReason | None = None,
    ) -> JobView:
        """Commit a complete page set and, on success, a payload atomically.

        The page rows, payload, transition, checkpoint and audit event are one SQLite
        transaction; a failure before commit leaves none of them. A retry with the same key
        is idempotent and completes confirmation if the commit already happened. The JobStore
        change is R3-reviewed: see the T-009 design section 4.
        """
        _check_job_id(job_id)
        _check_key(key)
        _check_actor(actor)
        page_tuple = tuple(pages)
        if not page_tuple or any(not isinstance(page, PageCommit) for page in page_tuple):
            raise InvalidJobRequest("pages must be a non-empty sequence of PageCommit")
        if payload is not None and not isinstance(payload, PayloadCommit):
            raise InvalidJobRequest("payload must be a PayloadCommit")
        if payload is not None and reason is not None:
            raise InvalidJobRequest("a successful extraction cannot carry a failure reason")
        if payload is None:
            if reason is None:
                raise InvalidJobRequest("a failed extraction requires a reason")
            if any(page.decision != "UNUSABLE" for page in page_tuple):
                raise InvalidJobRequest("a failed extraction must contain only UNUSABLE pages")
            if reason not in (JobReason.STAGE_ERROR, JobReason.WORKER_INTERRUPTED):
                raise InvalidJobRequest("a failed extraction requires a worker/stage error reason")
        view = self.get_input(job_id)
        target = S.EXTRACTED if payload is not None else S.FAILED
        for _ in range(MAX_ATTEMPTS):
            intent = secrets.token_hex(32)
            self._phase1(intent, job_id)
            self._fault("after_phase1")
            try:
                n = self._phase2(
                    intent,
                    job_id,
                    key,
                    target,
                    reason,
                    actor,
                    None,
                    pages=page_tuple,
                    payload=payload,
                    expected_input=view,
                    include_input_hash=False,
                )
            except StaleBase:
                continue
            self._confirm_after_commit(job_id, n)
            return self.get_job(job_id)
        raise StaleBase("the store kept changing; retry")

    def get_ocr_failure(self, job_id: str) -> OcrFailureRecord | None:
        """Return the latest durable OCR failure for a job, or None if none was recorded."""
        _check_job_id(job_id)
        with self._read_txn():
            proven = self._audited_ocr_failure_hash(job_id)
            row = self._conn.execute(
                "SELECT job_id, payload_sha256, page_number, reason_code, engine_id,"
                " install_hint, availability, created_at"
                " FROM job_ocr_failures WHERE job_id = ?"
                " ORDER BY created_at DESC, failure_id DESC LIMIT 1",
                (job_id,),
            ).fetchone()
        if row is None:
            if proven is not None:
                raise JobStoreCorruptError("an audited OCR failure record is missing")
            return None
        record = OcrFailureRecord(
            job_id=str(row[0]),
            payload_sha256=str(row[1]),
            page_number=None if row[2] is None else int(row[2]),
            reason_code=str(row[3]),
            engine_id=None if row[4] is None else str(row[4]),
            install_hint=None if row[5] is None else str(row[5]),
            availability=None if row[6] is None else str(row[6]),
            created_at=str(row[7]),
        )
        if hashlib.sha256(canonical_bytes(asdict(record))).hexdigest() != proven:
            raise JobStoreCorruptError("an OCR failure record does not match its audit event")
        return record

    def _audited_ocr_failure_hash(self, job_id: str) -> str | None:
        """The record hash in the job's audit history, after that history is validated."""
        rows = self._conn.execute(
            "SELECT audit_seq FROM job_transitions WHERE job_id = ? ORDER BY n DESC", (job_id,)
        ).fetchall()
        if not rows:
            return None
        self._validate_job(job_id)
        by_seq = {e.seq: e for e in self._audit.iter_entries().entries}
        for (audit_seq,) in rows:
            found = by_seq[int(audit_seq)].object_hashes.get("ocr_failure")
            if found is not None:
                return str(found)
        return None

    def commit_ocr_result(
        self,
        job_id: str,
        *,
        key: str,
        actor: str,
        pages: tuple[PageCommit, ...] | list[PageCommit],
        payload: PayloadCommit | None = None,
        reason: JobReason | None = None,
        expected_payload_sha256: str | None = None,
        ocr_failure: OcrFailureRecord | None = None,
    ) -> JobView:
        """Commit an OCR page set, and on success its replacement payload, atomically.

        T-010 success is EXTRACTED -> EXTRACTED: the job stays EXTRACTED while its page
        rows and payload are replaced in one audited transaction. T-010 failure is
        EXTRACTED -> FAILED, marks the failed page UNUSABLE, leaves non-OCR pages as the
        last successful set, and deletes any prior payload. Retry with the same key is
        idempotent; a changed result conflicts.
        """
        _check_job_id(job_id)
        _check_key(key)
        _check_actor(actor)
        page_tuple = tuple(pages)
        if not page_tuple or any(not isinstance(page, PageCommit) for page in page_tuple):
            raise InvalidJobRequest("pages must be a non-empty sequence of PageCommit")
        if payload is not None and not isinstance(payload, PayloadCommit):
            raise InvalidJobRequest("payload must be a PayloadCommit")
        if payload is not None and reason is not None:
            raise InvalidJobRequest("an OCR success cannot carry a failure reason")
        if payload is None:
            if reason is None:
                raise InvalidJobRequest("an OCR failure requires a reason")
            if reason not in (JobReason.STAGE_ERROR, JobReason.WORKER_INTERRUPTED):
                raise InvalidJobRequest("an OCR failure requires a worker/stage error reason")
        view = self.get_input(job_id)
        target = S.EXTRACTED if payload is not None else S.FAILED
        for _ in range(MAX_ATTEMPTS):
            intent = secrets.token_hex(32)
            self._phase1(intent, job_id)
            self._fault("after_phase1")
            try:
                n = self._phase2(
                    intent,
                    job_id,
                    key,
                    target,
                    reason,
                    actor,
                    None,
                    pages=page_tuple,
                    payload=payload,
                    expected_input=view,
                    include_input_hash=False,
                    expected_payload_sha256=expected_payload_sha256,
                    ocr_failure=ocr_failure,
                    ocr=True,
                )
            except StaleBase:
                continue
            self._confirm_after_commit(job_id, n)
            return self.get_job(job_id)
        raise StaleBase("the store kept changing; retry")

    # ------------------------------------------------------------------ the writer

    def _write(
        self,
        job_id: str,
        raw_key: str,
        target: JobState | None,
        reason: JobReason | None,
        actor: str,
        record: InputRecord | None = None,
    ) -> JobView:
        """Two-phase audit-first write. ``target is None`` means job creation."""
        for _ in range(MAX_ATTEMPTS):
            intent = secrets.token_hex(32)
            self._phase1(intent, job_id)
            self._fault("after_phase1")
            try:
                n = self._phase2(intent, job_id, raw_key, target, reason, actor, record)
            except StaleBase:
                continue
            self._confirm_after_commit(job_id, n)
            return self.get_job(job_id)
        raise StaleBase("the store kept changing; retry")

    def _phase1(self, intent: str, job_id: str) -> None:
        with self._txn():
            self._maintenance_check()
            now = self._now()
            self._conn.execute(
                "INSERT INTO pending_ops (intent, base, job_id, created_at) VALUES (?, ?, ?, ?)",
                (intent, self.head(), job_id, now),
            )

    def _phase2(
        self,
        intent: str,
        job_id: str,
        raw_key: str,
        target: JobState | None,
        reason: JobReason | None,
        actor: str,
        record: InputRecord | None,
        pages: tuple[PageCommit, ...] | None = None,
        payload: PayloadCommit | None = None,
        expected_input: InputView | None = None,
        include_input_hash: bool = True,
        ocr: bool = False,
        expected_payload_sha256: str | None = None,
        ocr_failure: OcrFailureRecord | None = None,
    ) -> int:
        """Return the transition number now committed for this request (new or replayed).

        Errors that must also remove the pending row are raised after that deletion commits.
        """
        deferred: Exception | None = None
        n = 0
        with self._txn():
            self._maintenance_check()  # step 2
            now = self._now()  # clock read once, while the write lock is held
            pending = self._conn.execute(
                "SELECT base FROM pending_ops WHERE intent = ?", (intent,)
            ).fetchone()
            head = self.head()
            if pending is None or pending[0] != head:
                self._conn.execute("DELETE FROM pending_ops WHERE intent = ?", (intent,))
                deferred = StaleBase("another writer committed first")
            else:
                try:
                    self._verify_store_integrity(self._audit.iter_entries())
                    n = self._phase2_body(
                        intent,
                        job_id,
                        raw_key,
                        target,
                        reason,
                        actor,
                        head,
                        now,
                        record,
                        pages=pages,
                        payload=payload,
                        expected_input=expected_input,
                        include_input_hash=include_input_hash,
                        expected_payload_sha256=expected_payload_sha256,
                        ocr_failure=ocr_failure,
                        ocr=ocr,
                    )
                except (JobStoreError, StateMachineError) as exc:
                    self._conn.execute("DELETE FROM pending_ops WHERE intent = ?", (intent,))
                    deferred = exc
        if deferred is not None:
            raise deferred
        self._fault("after_commit")
        return n

    def _phase2_body(
        self,
        intent: str,
        job_id: str,
        raw_key: str,
        target: JobState | None,
        reason: JobReason | None,
        actor: str,
        head: str,
        now: str,
        input_record: InputRecord | None,
        pages: tuple[PageCommit, ...] | None = None,
        payload: PayloadCommit | None = None,
        expected_input: InputView | None = None,
        include_input_hash: bool = True,
        ocr: bool = False,
        expected_payload_sha256: str | None = None,
        ocr_failure: OcrFailureRecord | None = None,
    ) -> int:
        effective_target = S.CREATED if target is None else target
        idem = _idem(job_id, raw_key)
        request = _request(job_id, effective_target, reason, actor)

        if expected_input is not None:
            current = self._recorded_input(job_id)
            try:
                check_staged_file(self._workspace, job_id, current.input_sha256, current.size_bytes)
            except IngestStorageError:
                raise InputUnavailable("the staged input is missing or has changed") from None
            if (current.input_sha256, current.page_count) != (
                expected_input.input_sha256,
                expected_input.page_count,
            ):
                raise InputUnavailable("the staged input no longer matches the recorded input")
            self._validate_extraction_pages(pages, payload, current, ocr=ocr)
        else:
            self._validate_extraction_pages(pages, payload, None, ocr=ocr)

        existing = self._conn.execute(
            "SELECT n, request, to_state, reason, pages_sha256, payload_sha256"
            " FROM job_transitions WHERE job_id = ? AND idem = ?",
            (job_id, idem),
        ).fetchone()
        if existing is not None:  # idempotent replay, or a conflicting reuse of the key
            if existing[1] != request:
                raise IdempotencyConflict("idempotency key already used for a different request")
            if input_record is not None and self._inputs(job_id).get(job_id) != _commitment(
                input_record
            ):
                raise IdempotencyConflict("idempotency key already used for a different input")
            if pages is not None or payload is not None:
                self._assert_existing_extraction(job_id, existing, pages, payload)
            self._conn.execute("DELETE FROM pending_ops WHERE intent = ?", (intent,))
            return int(existing[0])

        if ocr and payload is not None:
            # T-010 success: EXTRACTED -> EXTRACTED, an audited no-op state update that
            # replaces the complete page set and payload atomically.
            if target is not S.EXTRACTED or reason is not None:
                raise InvalidJobRequest("an OCR success must target EXTRACTED without a reason")
            before, count = self._load(job_id)
            self._validate_job(job_id)
            if before.state is not S.EXTRACTED:
                raise IllegalTransition("OCR success requires an EXTRACTED job")
            if expected_payload_sha256 is not None:
                current_payload = self._current_payload(job_id)
                current_hash = current_payload[0] if current_payload is not None else None
                if current_hash != expected_payload_sha256:
                    raise ConcurrentModification("the extraction changed since it was read")
            if pages is None:
                raise InvalidJobRequest("OCR success requires a page set")
            current_pages = self._current_page_commits(job_id)
            current_payload = self._current_payload(job_id)
            if (
                tuple(pages) == current_pages
                and current_payload is not None
                and current_payload[0] == payload.payload_sha256
                and current_payload[1] == payload.payload
            ):
                raise IdempotencyConflict("OCR result already committed under another key")
            record = replace(before, last_key=idem, reason=None, failed_from=None)
            from_state = S.EXTRACTED.value
            n = count + 1
        elif target is None:
            if self._conn.execute("SELECT 1 FROM jobs WHERE job_id = ?", (job_id,)).fetchone():
                raise IdempotencyConflict("job already exists")
            record = JobRecord(state=S.CREATED, last_key=idem)
            from_state = None
            n = 1
        else:
            before, count = self._load(job_id)
            self._validate_job(job_id)  # never build on a history that does not hold together
            if ocr and expected_payload_sha256 is not None:
                current_payload = self._current_payload(job_id)
                if current_payload is None or current_payload[0] != expected_payload_sha256:
                    raise ConcurrentModification(
                        "the extraction changed before the OCR failure was recorded"
                    )
            record = transition(before, target, None if reason is None else reason.value, idem)
            self._check_reason_shape(before.state, target, reason)
            if input_record is not None and before.state is not S.CREATED:
                raise IllegalTransition("an input is recorded only by the first ingest")
            from_state = before.state.value
            n = count + 1

        pages_sha256 = self._pages_sha256(pages)
        payload_sha256 = payload.payload_sha256 if payload is not None else None
        hashes = {"idem": idem, "request": request, "lastc": head, "intent": intent}
        if reason is not None:
            hashes["rsn"] = _reason_hash(reason)
        if include_input_hash and input_record is not None:
            hashes["inp"] = _commitment(input_record)
        if pages_sha256 is not None:
            hashes["pages"] = pages_sha256
        if payload_sha256 is not None:
            hashes["payload"] = payload_sha256
        if ocr_failure is not None:
            hashes["ocr_failure"] = hashlib.sha256(canonical_bytes(asdict(ocr_failure))).hexdigest()
        entry = self._audit.append(
            {
                "actor": actor,
                "action": _action_for(n, effective_target),
                "job_id": job_id,
                "object_hashes": hashes,
                "outcome": "ok",
            }
        )
        self._fault("after_audit_append")
        self._store_job(job_id, record, n)
        if input_record is not None:
            self._insert_input(job_id, input_record)
        stage = (
            None
            if from_state is None
            else _CHECKPOINT_BY_PAIR.get((JobState(from_state), effective_target))
        )
        self._insert_transition(
            job_id,
            n,
            from_state,
            effective_target,
            reason,
            actor,
            idem,
            request,
            head,
            intent,
            entry,
            now,
            stage,
            pages_sha256,
            payload_sha256,
        )
        if ocr_failure is not None:
            if payload is not None:
                raise InvalidJobRequest("an OCR failure record requires no payload")
            current_payload = self._current_payload(job_id)
            if current_payload is None or current_payload[0] != ocr_failure.payload_sha256:
                raise ConcurrentModification(
                    "the extraction changed before the OCR failure was recorded"
                )
            self._insert_ocr_failure(job_id, ocr_failure)
        if pages is not None:
            clear_artifacts = ocr or from_state == S.INGESTED.value
            if clear_artifacts:
                self._conn.execute("DELETE FROM job_pages WHERE job_id = ?", (job_id,))
            self._insert_pages(job_id, pages)
            if payload is not None:
                if clear_artifacts:
                    self._conn.execute("DELETE FROM job_payloads WHERE job_id = ?", (job_id,))
                self._insert_payload(job_id, payload, now)
            elif clear_artifacts:
                # A terminal OCR failure leaves no consumable extraction payload.
                self._conn.execute("DELETE FROM job_payloads WHERE job_id = ?", (job_id,))
        self._conn.execute("DELETE FROM pending_ops WHERE intent = ?", (intent,))
        self._fault("before_commit")
        return n

    def _current_page_commits(self, job_id: str) -> tuple[PageCommit, ...]:
        rows = self._conn.execute(
            "SELECT page, decision, reason_code, page_width, page_height, rotation"
            " FROM job_pages WHERE job_id = ? ORDER BY page",
            (job_id,),
        ).fetchall()
        return tuple(
            PageCommit(
                int(row[0]),
                str(row[1]),
                str(row[2]),
                float(row[3]),
                float(row[4]),
                int(row[5]),
            )
            for row in rows
        )

    def _current_payload(self, job_id: str) -> tuple[str, bytes] | None:
        row = self._conn.execute(
            "SELECT payload_sha256, payload FROM job_payloads WHERE job_id = ?",
            (job_id,),
        ).fetchone()
        return None if row is None else (str(row[0]), bytes(row[1]))

    @staticmethod
    def _pages_sha256(pages: tuple[PageCommit, ...] | None) -> str | None:
        if pages is None:
            return None
        body = [
            {
                "page": page.page,
                "decision": page.decision,
                "reason_code": page.reason_code,
                "page_width": page.page_width,
                "page_height": page.page_height,
                "rotation": page.rotation,
            }
            for page in pages
        ]
        return hashlib.sha256(canonical_bytes({"pages": body})).hexdigest()

    def _validate_extraction_pages(
        self,
        pages: tuple[PageCommit, ...] | None,
        payload: PayloadCommit | None,
        input_view: InputView | None,
        *,
        ocr: bool = False,
    ) -> None:
        if pages is None:
            if payload is not None:
                raise InvalidJobRequest("a payload requires a complete page set")
            return
        if input_view is None:
            raise InvalidJobRequest("an extraction commit requires a recorded input")
        if len(pages) != input_view.page_count:
            raise InvalidJobRequest("page set does not cover the input page count")
        if [page.page for page in pages] != list(range(1, input_view.page_count + 1)):
            raise InvalidJobRequest("page numbers must be 1..input page count without gaps")
        if payload is None:
            if ocr:
                # T-010 failure may leave other pages intact; the failed page is UNUSABLE.
                if not any(page.decision == "UNUSABLE" for page in pages):
                    raise InvalidJobRequest("an OCR failure must mark the failed page UNUSABLE")
                return
            if any(page.decision != "UNUSABLE" for page in pages):
                raise InvalidJobRequest("a failed extraction may only contain UNUSABLE pages")
            return
        if any(page.decision == "UNUSABLE" for page in pages):
            raise InvalidJobRequest("a successful extraction may not contain an UNUSABLE page")
        if payload.input_sha256 != input_view.input_sha256:
            raise InvalidJobRequest("payload input hash does not match the job input")
        if payload.page_count != input_view.page_count:
            raise InvalidJobRequest("payload page count does not match the job input")
        self._validate_payload_matches_pages(payload, pages)

    @staticmethod
    def _validate_payload_matches_pages(
        payload: PayloadCommit, pages: tuple[PageCommit, ...]
    ) -> None:
        try:
            data = json.loads(payload.payload)
        except (TypeError, ValueError) as exc:
            raise InvalidJobRequest("payload is not a valid extraction document") from exc
        if not isinstance(data, dict):
            raise InvalidJobRequest("payload is not a valid extraction document")
        if data.get("input_sha256") != payload.input_sha256:
            raise InvalidJobRequest("payload body input hash does not match the payload metadata")
        if data.get("page_count") != payload.page_count:
            raise InvalidJobRequest("payload body page count does not match the payload metadata")
        try:
            payload_pages = data["pages"]
        except KeyError as exc:
            raise InvalidJobRequest("payload is not a valid extraction document") from exc
        if not isinstance(payload_pages, list) or len(payload_pages) != len(pages):
            raise InvalidJobRequest("payload page count does not match the page set")
        for expected, actual in zip(pages, payload_pages, strict=True):
            if not isinstance(actual, dict):
                raise InvalidJobRequest("payload page is not an object")
            if actual.get("page_number") != expected.page:
                raise InvalidJobRequest("payload page number does not match the page set")
            if actual.get("decision") != expected.decision:
                raise InvalidJobRequest("payload page decision does not match the page set")
            if actual.get("reason_code") != expected.reason_code:
                raise InvalidJobRequest("payload page reason does not match the page set")
            if float(actual.get("page_width", 0)) != float(expected.page_width):
                raise InvalidJobRequest("payload page width does not match the page set")
            if float(actual.get("page_height", 0)) != float(expected.page_height):
                raise InvalidJobRequest("payload page height does not match the page set")
            if int(actual.get("rotation", -1)) != expected.rotation:
                raise InvalidJobRequest("payload page rotation does not match the page set")

    def _assert_existing_extraction(
        self,
        job_id: str,
        existing: tuple[object, ...],
        pages: tuple[PageCommit, ...] | None,
        payload: PayloadCommit | None,
    ) -> None:
        existing_pages = existing[4]
        existing_payload = existing[5]
        if pages is None and payload is None:
            return
        if pages is not None and existing_pages != self._pages_sha256(pages):
            raise IdempotencyConflict("idempotency key already used for different pages")
        if payload is not None and existing_payload != payload.payload_sha256:
            raise IdempotencyConflict("idempotency key already used for a different payload")

    @staticmethod
    def _check_reason_shape(before: JobState, target: JobState, reason: JobReason | None) -> None:
        """Reasons are a closed set tied to the kind of transition."""
        if target is S.FAILED:
            ok = reason in (JobReason.STAGE_ERROR, JobReason.WORKER_INTERRUPTED)
        elif target is S.CANCELLED:
            ok = reason in (JobReason.CANCELLED_BY_OWNER, JobReason.CANCELLED_BY_SYSTEM)
        elif before is S.FAILED:
            ok = reason is JobReason.RETRY_REQUESTED
        else:
            ok = reason is None
        if not ok:
            raise InvalidJobRequest("reason does not match the transition")

    def _store_job(self, job_id: str, record: JobRecord, n: int) -> None:
        self._conn.execute(
            "INSERT INTO jobs (job_id, state, retries, failed_from, last_reason, last_idem, n)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(job_id) DO UPDATE SET state = excluded.state,"
            " retries = excluded.retries, failed_from = excluded.failed_from,"
            " last_reason = excluded.last_reason, last_idem = excluded.last_idem, n = excluded.n",
            (
                job_id,
                record.state.value,
                record.retries,
                None if record.failed_from is None else record.failed_from.value,
                record.reason,
                record.last_key,
                n,
            ),
        )

    def _insert_input(self, job_id: str, record: InputRecord) -> None:
        self._conn.execute(
            f"INSERT INTO job_inputs ({_INPUT_COLUMNS})"  # noqa: S608
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                job_id,
                record.input_sha256,
                record.size_bytes,
                record.page_count,
                int(record.encrypted),
                record.encryption,
                SENSITIVITY,
                LAYOUT_VERSION,
                _commitment(record),
            ),
        )

    def _inputs(self, job_id: str | None = None) -> dict[str, str]:
        """Job id to verified input commitment, for one job or for all."""
        sql = f"SELECT {_INPUT_COLUMNS} FROM job_inputs"  # noqa: S608
        rows = (
            self._conn.execute(sql).fetchall()
            if job_id is None
            else self._conn.execute(sql + " WHERE job_id = ?", (job_id,)).fetchall()
        )
        return {str(r[0]): _checked_input(r)[1] for r in rows}

    def _insert_transition(
        self,
        job_id: str,
        n: int,
        from_state: str | None,
        target: JobState,
        reason: JobReason | None,
        actor: str,
        idem: str,
        request: str,
        base: str,
        intent: str,
        entry: AuditEntry,
        now: str,
        stage: str | None,
        pages_sha256: str | None,
        payload_sha256: str | None,
    ) -> None:
        self._conn.execute(
            f"INSERT INTO job_transitions ({_ROW_COLUMNS}, committed_at)"  # noqa: S608
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)",
            (
                job_id,
                n,
                from_state,
                target.value,
                None if reason is None else reason.value,
                actor,
                idem,
                request,
                base,
                intent,
                entry.seq,
                entry.entry_hash,
                pages_sha256,
                payload_sha256,
                now,
            ),
        )
        if stage is not None:
            self._conn.execute(
                "INSERT INTO checkpoints (job_id, transition_n, stage, committed_at)"
                " VALUES (?, ?, ?, ?)",
                (job_id, n, stage, now),
            )

    def _insert_pages(self, job_id: str, pages: tuple[PageCommit, ...]) -> None:
        for page in pages:
            self._conn.execute(
                "INSERT INTO job_pages"
                " (job_id, page, decision, reason_code, page_width, page_height, rotation)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    job_id,
                    page.page,
                    page.decision,
                    page.reason_code,
                    page.page_width,
                    page.page_height,
                    page.rotation,
                ),
            )

    def _insert_payload(self, job_id: str, payload: PayloadCommit, now: str) -> None:
        self._conn.execute(
            "INSERT INTO job_payloads"
            " (job_id, input_sha256, page_count, payload_sha256, payload, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                job_id,
                payload.input_sha256,
                payload.page_count,
                payload.payload_sha256,
                payload.payload,
                now,
            ),
        )

    def _insert_ocr_failure(self, job_id: str, record: OcrFailureRecord) -> None:
        self._conn.execute(
            "INSERT INTO job_ocr_failures"
            " (job_id, payload_sha256, page_number, reason_code, engine_id,"
            "  install_hint, availability, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                job_id,
                record.payload_sha256,
                record.page_number,
                record.reason_code,
                record.engine_id,
                record.install_hint,
                record.availability,
                record.created_at,
            ),
        )

    # ------------------------------------------------------------------ phase 3: confirmation

    def _confirm(self, job_id: str, n: int) -> None:
        with self._txn():
            self._confirm_in_txn(job_id, n)

    def _confirm_after_commit(self, job_id: str, n: int) -> None:
        """Phase 3. The transition is already committed, so a busy database is not a failure of
        the operation: report ``ConfirmationPending`` and let the caller replay the same key."""
        try:
            self._confirm(job_id, n)
        except sqlite3.OperationalError as exc:
            if self._conn.in_transaction:  # never leave a half-open transaction behind
                with suppress(sqlite3.Error):
                    self._conn.execute("ROLLBACK")
            raise ConfirmationPending(
                "transition committed; confirmation pending: retry with the same key"
            ) from exc

    def _confirm_in_txn(self, job_id: str, n: int) -> bool:
        """Append ``job.store.committed`` once and set ``conf_state = 1``. True if it changed."""
        self._maintenance_check()
        row = self._conn.execute(
            "SELECT conf_state, audit_entry_hash FROM job_transitions WHERE job_id = ? AND n = ?",
            (job_id, n),
        ).fetchone()
        if row is None:
            raise JobStoreCorruptError("committed transition is missing")
        if row[0] == 1:
            return False
        entry_hash = str(row[1])
        snapshot = self._audit.iter_entries()
        if not any(
            e.action == "job.store.committed"
            and e.object_hashes.get("committed_entry") == entry_hash
            for e in snapshot.entries
        ):
            self._audit.append(
                {
                    "actor": "system",
                    "action": "job.store.committed",
                    "job_id": job_id,
                    "object_hashes": {"committed_entry": entry_hash},
                    "outcome": "ok",
                }
            )
        self._fault("after_confirm_append")
        self._conn.execute(
            "UPDATE job_transitions SET conf_state = 1 WHERE job_id = ? AND n = ?", (job_id, n)
        )
        return True

    # ------------------------------------------------------------------ anchors

    def append_anchor(self, kind: str) -> None:
        """Append ``job.store.anchor`` (evidence only). ``kind`` is ``start`` or ``stop``."""
        if kind not in ("start", "stop"):
            raise InvalidJobRequest("anchor kind must be start or stop")
        with self._txn():
            self._maintenance_check()
            snapshot = self._audit.iter_entries()
            self._verify_store_integrity(snapshot)
            self._audit.append(
                {
                    "actor": "system",
                    "action": "job.store.anchor",
                    "job_id": None,
                    "object_hashes": {
                        "lastc": self.head(),
                        "headchk": snapshot.head_hash,
                        "akind": _kind_hash(kind),
                    },
                    "outcome": "ok",
                }
            )

    # ------------------------------------------------------------------ reconciliation

    def reconcile(self) -> ReconcileResult:
        """Compare the database with the audit log; fail closed unless evidence is positive.

        Runs in one ``BEGIN IMMEDIATE`` transaction over a verified audit snapshot (taken after
        the write lock, so no writer can be between its audit append and its commit).
        """
        with self._txn():
            self._maintenance_check()
            snapshot = self._audit.iter_entries()
            rows = self._all_rows()
            plan = self._reconcile_plan(snapshot, rows)
            aborted = 0
            for event in plan.unmatched:
                self._audit.append(
                    {
                        "actor": "system",
                        "action": "job.transition.aborted",
                        "job_id": event.job_id,
                        "object_hashes": {"aborted_entry": event.entry_hash},
                        "outcome": "failed",
                    }
                )
                aborted += 1
            confirmed = 0
            for row in rows:
                if row.conf_state == 0 and self._confirm_in_txn(row.job_id, row.n):
                    confirmed += 1
            removed = 0
            for intent in plan.stale_pending:
                removed += self._conn.execute(
                    "DELETE FROM pending_ops WHERE intent = ?", (intent,)
                ).rowcount
            removed += self._conn.execute(
                "DELETE FROM pending_ops WHERE base != ?", (self.head(),)
            ).rowcount
            for intent in plan.resolved_intents:
                removed += self._conn.execute(
                    "DELETE FROM pending_ops WHERE intent = ?", (intent,)
                ).rowcount
        return ReconcileResult(aborted=aborted, confirmed=confirmed, pending_removed=removed)

    # ------------------------------------------------------------------ history validation

    def _verify_store_integrity(self, snapshot: AuditSnapshot) -> None:
        """Whole-store check run under the write lock before ANY write (create and anchor too).

        Every job is replayed through T-003, every committed row is proven against its audit event
        and the row bases must chain. A database that disagrees with the audit log (for example the
        audit log was deleted or replaced) refuses the write, and nothing is appended.
        """
        rows = self._all_rows()
        self._validate_all_jobs(rows)
        by_seq = {e.seq: e for e in snapshot.entries}
        inputs = self._inputs()
        _check_inputs_have_ingest(rows, inputs)
        previous = GENESIS_HASH
        for r in rows:
            _check_row_against_audit(r, by_seq, inputs)
            if r.base != previous:
                raise JobStoreCorruptError("a committed row does not match its audit event")
            previous = r.audit_entry_hash
        self._check_audit_completeness({r.audit_entry_hash for r in rows}, snapshot)

    @staticmethod
    def _check_audit_completeness(row_hashes: set[str], snapshot: AuditSnapshot) -> None:
        """The reverse direction: nothing the audit log proves may be missing from the database.

        Same conditions, errors and evidence rules as ``_reconcile_plan`` (steps 1-2): a confirmed
        commit, a job event's starting state or an anchor's commit that the database lacks means
        rows were deleted or an older database was restored (``DatabaseBehindAudit``). An unmatched,
        unconfirmed event whose own predecessor exists is NOT refused here: that is the ordinary
        crash leftover, and only ``reconcile()`` may mark it aborted, with positive evidence.
        """
        for e in snapshot.entries:
            if e.action == "job.store.committed":
                _check_marker(e, "committed_entry", "ok")
                if e.object_hashes["committed_entry"] not in row_hashes:
                    raise DatabaseBehindAudit("a confirmed commit is missing from the database")
            elif e.action == "job.store.anchor" or _is_job_event(e):
                lastc = e.object_hashes.get("lastc")
                if lastc is None:
                    raise JobStoreCorruptError("a job event is malformed")
                if lastc != GENESIS_HASH and lastc not in row_hashes:
                    raise DatabaseBehindAudit(
                        "the audit log references a commit this database lacks"
                    )

    def _validate_all_jobs(self, rows: list[_Row]) -> None:
        """Every job's persisted state must equal the replay of its committed transitions."""
        by_job: dict[str, list[_Row]] = {}
        for r in rows:
            by_job.setdefault(r.job_id, []).append(r)
        job_ids = {str(r[0]) for r in self._conn.execute("SELECT job_id FROM jobs").fetchall()}
        checkpoint_jobs = {
            str(r[0]) for r in self._conn.execute("SELECT job_id FROM checkpoints").fetchall()
        }
        if set(by_job) != job_ids or not checkpoint_jobs <= job_ids:
            raise JobStoreCorruptError("jobs, transitions or checkpoints do not match")
        for job_id, job_rows in by_job.items():
            self._validate_rows(job_id, job_rows)

    def _validate_job(self, job_id: str) -> None:
        found = self._conn.execute(
            f"SELECT {_ROW_COLUMNS} FROM job_transitions WHERE job_id = ?",  # noqa: S608
            (job_id,),
        ).fetchall()
        job_rows = [_Row(*r) for r in found]
        self._validate_rows(job_id, job_rows)
        # Self-consistency is not enough: every row must be backed by its genuine audit event
        # before the state is trusted (lock order: SQLite write lock held, then audit read lock).
        by_seq = {e.seq: e for e in self._audit.iter_entries().entries}
        inputs = self._inputs(job_id)
        _check_inputs_have_ingest(job_rows, inputs)
        for r in job_rows:
            _check_row_against_audit(r, by_seq, inputs)

    def _validate_rows(self, job_id: str, rows: list[_Row]) -> None:
        """Replay ``rows`` through the T-003 state machine and compare with the jobs table."""
        if not rows:
            raise JobStoreCorruptError("a job has no transition history")
        rows = sorted(rows, key=lambda r: r.n)
        record: JobRecord | None = None
        expected_checkpoints: list[tuple[int, str]] = []
        try:
            for index, r in enumerate(rows):
                to = JobState(r.to_state)
                reason = None if r.reason is None else JobReason(r.reason)
                if r.n != index + 1:
                    raise JobStoreCorruptError("transition numbers are not continuous")
                if record is None:
                    if r.from_state is not None or to is not S.CREATED or reason is not None:
                        raise JobStoreCorruptError("a job does not start with its creation")
                    record = JobRecord(state=S.CREATED, last_key=r.idem)
                else:
                    if r.from_state != record.state.value:
                        raise JobStoreCorruptError("a transition does not follow the previous one")
                    if to is record.state and reason is None:
                        # T-010 audited OCR no-op: EXTRACTED -> EXTRACTED with new key.
                        record = replace(record, last_key=r.idem)
                        if r.request != _request(job_id, to, reason, r.actor):
                            raise JobStoreCorruptError("a transition's request hash does not match")
                        continue
                    before = record
                    record = transition(
                        before, to, None if reason is None else reason.value, r.idem
                    )
                    if record.last_key != r.idem:  # a replay can never be a distinct history row
                        raise JobStoreCorruptError("a transition repeats the previous request")
                    self._check_reason_shape(before.state, to, reason)
                    stage = _CHECKPOINT_BY_PAIR.get((before.state, to))
                    if stage is not None:
                        expected_checkpoints.append((r.n, stage))
                if r.request != _request(job_id, to, reason, r.actor):
                    raise JobStoreCorruptError("a transition's request hash does not match")
        except (ValueError, StateMachineError, JobStoreError) as exc:
            if isinstance(exc, JobStoreCorruptError):
                raise
            raise JobStoreCorruptError("a job's transition history is invalid") from exc
        assert record is not None  # noqa: S101 - rows is non-empty
        job = self._conn.execute(
            "SELECT state, retries, failed_from, last_reason, last_idem, n FROM jobs"
            " WHERE job_id = ?",
            (job_id,),
        ).fetchone()
        expected = (
            record.state.value,
            record.retries,
            None if record.failed_from is None else record.failed_from.value,
            record.reason,
            record.last_key,
            len(rows),
        )
        if job is None or tuple(job) != expected:
            raise JobStoreCorruptError("a job row does not match its transition history")
        stored = [
            (int(c[0]), str(c[1]))
            for c in self._conn.execute(
                "SELECT transition_n, stage FROM checkpoints WHERE job_id = ?"
                " ORDER BY transition_n",
                (job_id,),
            ).fetchall()
        ]
        if stored != expected_checkpoints:
            raise JobStoreCorruptError("checkpoints do not match the transition history")

    def _validate_extraction_rows(self, job_id: str) -> None:
        """Verify that a non-failed job has a complete, hash-consistent extraction.

        This is called from ``reconcile`` for every committed row; it is a pure
        read/raise check and never mutates the store.
        """
        input_row = self._conn.execute(
            f"SELECT {_INPUT_COLUMNS} FROM job_inputs WHERE job_id = ?",  # noqa: S608
            (job_id,),
        ).fetchone()
        if input_row is None:
            raise JobStoreCorruptError("an extraction has no input row")
        record, _ = _checked_input(input_row)
        job = self._conn.execute("SELECT state FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        if job is None:
            raise JobStoreCorruptError("an extraction has no job row")
        state = JobState(str(job[0]))
        if state in (S.CREATED, S.INGESTED):
            raise JobStoreCorruptError("a job before extraction has page or payload rows")
        page_rows = self._conn.execute(
            "SELECT page, decision, reason_code, page_width, page_height, rotation"
            " FROM job_pages WHERE job_id = ? ORDER BY page",
            (job_id,),
        ).fetchall()
        payload_row = self._conn.execute(
            "SELECT input_sha256, page_count, payload_sha256, payload"
            " FROM job_payloads WHERE job_id = ?",
            (job_id,),
        ).fetchone()
        if state is S.FAILED:
            if payload_row is not None:
                raise JobStoreCorruptError("a failed job has a payload")
            if page_rows:
                if [int(row[0]) for row in page_rows] != list(range(1, record.page_count + 1)):
                    raise JobStoreCorruptError("a failed job page set is incomplete")
                if any(str(row[1]) != "UNUSABLE" for row in page_rows):
                    raise JobStoreCorruptError(
                        "a failed job has a classified page without a payload"
                    )
            return
        last = self._conn.execute(
            "SELECT pages_sha256, payload_sha256 FROM job_transitions"
            " WHERE job_id = ? ORDER BY n DESC LIMIT 1",
            (job_id,),
        ).fetchone()
        if state is S.EXTRACTED and last is not None and last[0] is None and last[1] is None:
            # T-006A stage transition with no extraction payload; it is not a T-009 commit.
            return
        if payload_row is None:
            raise JobStoreCorruptError("an extracted job has no payload")
        if len(page_rows) != record.page_count or [int(row[0]) for row in page_rows] != list(
            range(1, record.page_count + 1)
        ):
            raise JobStoreCorruptError("page rows do not cover the input")
        if any(str(row[1]) == "UNUSABLE" for row in page_rows):
            raise JobStoreCorruptError("a consumable extraction has an UNUSABLE page")
        if str(payload_row[0]) != record.input_sha256 or int(payload_row[1]) != record.page_count:
            raise JobStoreCorruptError("payload metadata does not match the input")
        payload = bytes(payload_row[3])
        if hashlib.sha256(payload).hexdigest() != str(payload_row[2]):
            raise JobStoreCorruptError("payload hash does not match stored bytes")
        try:
            payload_commit = PayloadCommit(
                str(payload_row[0]),
                int(payload_row[1]),
                str(payload_row[2]),
                payload,
            )
        except (InvalidJobRequest, TypeError, ValueError) as exc:
            raise JobStoreCorruptError("a payload row is invalid") from exc
        self._validate_payload_matches_pages(
            payload_commit,
            tuple(
                PageCommit(
                    int(row[0]),
                    str(row[1]),
                    str(row[2]),
                    float(row[3]),
                    float(row[4]),
                    int(row[5]),
                )
                for row in page_rows
            ),
        )

    def _reconcile_plan(self, snapshot: AuditSnapshot, rows: list[_Row]) -> _Plan:
        self._validate_all_jobs(rows)
        by_seq = {e.seq: e for e in snapshot.entries}
        by_hash = {e.entry_hash: e for e in snapshot.entries}
        row_hashes = {r.audit_entry_hash for r in rows}

        # Step 1: every committed row matches its audit event exactly, and bases chain.
        inputs = self._inputs()
        _check_inputs_have_ingest(rows, inputs)
        previous = GENESIS_HASH
        for r in rows:
            _check_row_against_audit(r, by_seq, inputs)
            if r.base != previous:
                raise JobStoreCorruptError("a committed row does not match its audit event")
            previous = r.audit_entry_hash

        events: list[AuditEntry] = []
        confirmations: dict[str, AuditEntry] = {}
        aborted: dict[str, AuditEntry] = {}
        referenced: set[str] = set()  # hashes named as `lastc` by any job-store event
        for e in snapshot.entries:
            if not e.action.startswith("job."):
                continue
            hashes = e.object_hashes
            if e.action == "job.store.committed":
                _check_marker(e, "committed_entry", "ok")
                target = hashes["committed_entry"]
                if target in confirmations:
                    raise JobStoreCorruptError("invalid or duplicate commit confirmation")
                confirmations[target] = e
            elif e.action == "job.transition.aborted":
                _check_marker(e, "aborted_entry", "failed")
                target = hashes["aborted_entry"]
                if target in aborted:
                    raise JobStoreCorruptError("invalid or duplicate aborted marker")
                aborted[target] = e
            elif e.action == "job.store.anchor":
                lastc = hashes.get("lastc")
                headchk = hashes.get("headchk")
                preceding = GENESIS_HASH if e.seq == 0 else by_seq[e.seq - 1].entry_hash
                if (
                    set(hashes) != {"lastc", "headchk", "akind"}
                    or lastc is None
                    or e.actor != "system"
                    or e.outcome != "ok"
                    or e.job_id is not None
                    or hashes.get("akind") not in (_kind_hash("start"), _kind_hash("stop"))
                    or headchk != preceding
                ):
                    raise JobStoreCorruptError("invalid anchor")
                if lastc != GENESIS_HASH and lastc not in row_hashes:
                    raise DatabaseBehindAudit("an anchor references a commit this database lacks")
                referenced.add(lastc)
            elif _is_job_event(e):
                keys = set(hashes)
                if e.action == "job.transition.ingested":
                    keys.discard("inp")  # optional, only on ingest; rows prove its value
                allowed = {"idem", "request", "lastc", "intent"}
                if "rsn" in keys:
                    allowed.add("rsn")
                if "pages" in keys:
                    allowed.add("pages")
                if "payload" in keys:
                    allowed.add("payload")
                if e.action == _action_for(2, S.FAILED) and "ocr_failure" in keys:
                    allowed.add("ocr_failure")
                if (
                    not keys <= allowed
                    or e.actor not in ACTORS
                    or e.outcome != "ok"
                    or e.job_id is None
                ):
                    raise JobStoreCorruptError("invalid job event")
                events.append(e)
                referenced.add(hashes["lastc"])
            else:
                raise JobStoreCorruptError("unknown job event")

        # A confirmation or aborted marker must name a real transition event of the same job.
        for markers in (confirmations, aborted):
            for target, marker in markers.items():
                named = by_hash.get(target)
                if named is None or not _is_job_event(named) or named.job_id != marker.job_id:
                    raise JobStoreCorruptError("a marker references the wrong event")

        # Step 2: nothing the audit log proves may be missing from the database.
        for target in confirmations:
            if target not in row_hashes:
                raise DatabaseBehindAudit("a confirmed commit is missing from the database")
        for target in aborted:
            if target in row_hashes or target in confirmations or target not in by_hash:
                raise JobStoreCorruptError(
                    "an aborted marker references a committed or unknown event"
                )
        for r in rows:
            if r.conf_state == 1 and r.audit_entry_hash not in confirmations:
                raise JobStoreCorruptError("a confirmed row has no confirmation event")

        # Step 3: an unmatched `ok` event is aborted only with positive evidence.
        pending = {
            str(p[0]): str(p[1])
            for p in self._conn.execute("SELECT intent, base FROM pending_ops").fetchall()
        }
        pending_intents = set(pending)
        audit_intents = {
            str(e.object_hashes["intent"]) for e in events if "intent" in e.object_hashes
        }
        stale_pending = tuple(sorted(pending_intents - audit_intents))
        unmatched: list[AuditEntry] = []
        resolved: list[str] = [r.intent for r in rows]
        for e in events:
            if e.entry_hash in row_hashes or e.entry_hash in aborted:
                continue
            lastc = e.object_hashes["lastc"]
            if lastc != GENESIS_HASH and lastc not in row_hashes:
                raise DatabaseBehindAudit("an event started from a state this database lacks")
            if e.entry_hash in confirmations or e.entry_hash in referenced:
                raise DatabaseBehindAudit("a later event depends on an unmatched event")
            sibling = any(r.base == lastc and r.audit_seq > e.seq for r in rows)
            intent = e.object_hashes["intent"]
            has_pending = pending.get(intent) == lastc
            if not (sibling or has_pending):
                raise DatabaseBehindAudit("no positive evidence that the event never committed")
            unmatched.append(e)
            resolved.append(intent)
        return _Plan(tuple(unmatched), tuple(resolved), stale_pending)
