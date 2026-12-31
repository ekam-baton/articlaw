"""Append-only, hash-chained audit log (MS section 4.5, T-004). R3: money, audit and policy tier.

What this module guarantees, and what it does not
-------------------------------------------------
Each entry stores ``seq``, ``prev_hash`` and ``entry_hash``. The hash is SHA-256 over a fixed
domain prefix plus the canonical serialisation (sorted keys, compact separators, UTF-8) of every
other field, so changing, deleting, inserting or reordering an entry breaks the chain and
``verify_chain`` reports where.

Limits that no hash chain can remove (tested and documented, not hidden):

- Someone who can rewrite the whole file can recompute every later hash. That is only detected
  by comparing with a head hash stored OUTSIDE this machine (``export_head`` / ``HeadExport``).
- Truncating the final entries, or deleting the file, is likewise only detected against such an
  exported head. Without one, ``verify_chain`` cannot know that entries once existed.
- The log is local. It does not stop an administrator from replacing the whole workspace.

Events carry NO free text except an optional, short ``override_reason`` that is screened for
identifier-shaped content (best effort, heuristic). Every other field is restricted to a strict
character set. Document content, passwords, tokens and personal identifiers never belong here.

Event fields (allowlist, supplied by callers): ``actor``, ``action``, ``job_id``,
``object_hashes`` (name -> SHA-256 hex), ``override_reason``, ``outcome``. The chain manages
``seq``, ``ts`` (UTC), ``prev_hash`` and ``entry_hash``; callers may not set them.

Storage: one canonical JSON object per line (JSON Lines), opened append-only, written with a
single write, flushed and fsynced. EVERY append first verifies the WHOLE existing chain
(every line, every link, the genesis link, the last entry) under the same lock that guards the
write, and refuses, writing nothing and repairing nothing, if any part is damaged. That makes each
append O(size of the log), a deliberate cost; rotation or checkpointing is a later task.
New files are created with mode 0o600 where the OS honours it. Appends hold an exclusive OS
file lock so two processes (worker and dashboard) cannot fork
the chain. Symbolic links and non-regular files are refused where the OS supports it. The
Windows lock path (``msvcrt``) is NOT validated yet (T-020).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import stat
import sys
import threading
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from typing import Any, Final

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

__all__ = [
    "GENESIS_HASH",
    "MAX_LINE_BYTES",
    "AuditCorruptError",
    "AuditEntry",
    "AuditError",
    "AuditLog",
    "AuditSchemaError",
    "AuditSnapshot",
    "HeadExport",
    "LaunchCheck",
    "VerifyFailure",
    "VerifyResult",
    "canonical_bytes",
    "launch_check",
    "read_head_export",
    "verify_chain",
    "write_head_export",
]

GENESIS_HASH: Final = "0" * 64
MAX_LINE_BYTES: Final = 4096
MAX_OBJECT_HASHES: Final = 16
MAX_REASON_CHARS: Final = 200
_DOMAIN: Final = b"articlaw-audit-v1\n"
_OUTCOMES: Final = frozenset({"ok", "failed", "denied"})

_CALLER_FIELDS: Final = frozenset(
    {"actor", "action", "job_id", "object_hashes", "override_reason", "outcome"}
)
_RESERVED_FIELDS: Final = frozenset({"seq", "ts", "prev_hash", "entry_hash"})
_STORED_FIELDS: Final = _CALLER_FIELDS | _RESERVED_FIELDS

_ACTOR_RE: Final = re.compile(r"[a-z][a-z0-9_.\-]{0,31}", re.ASCII)
_ACTION_RE: Final = re.compile(r"[a-z][a-z0-9_]{0,31}(?:\.[a-z][a-z0-9_]{0,31}){0,3}", re.ASCII)
_JOB_RE: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9_\-]{0,63}", re.ASCII)
_NAME_RE: Final = re.compile(r"[a-z][a-z0-9_]{0,47}", re.ASCII)
_HASH_RE: Final = re.compile(r"[0-9a-f]{64}", re.ASCII)
_TS_RE: Final = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}Z", re.ASCII)
_HEAD_RE: Final = re.compile(
    r"articlaw-audit-head-v1 entries=(0|[1-9]\d{0,15}) head=([0-9a-f]{64})\n?", re.ASCII
)

# Names that must never appear as a field name, whatever their value.
_FORBIDDEN_COMPACT: Final = (
    "password",
    "passwd",
    "passphrase",
    "secret",
    "token",
    "apikey",
    "credential",
    "privatekey",
    "aadhaar",
    "aadhar",
)
_FORBIDDEN_SEGMENTS: Final = frozenset({"pan", "otp", "pin", "cvv", "pwd", "key"})

# Best-effort screens for identifier-shaped text in override_reason (heuristic, not proof).
_SENSITIVE_REASON: Final = (
    re.compile(r"(?:\d[ \-]?){9,}\d"),  # long digit runs: phone, account, Aadhaar
    re.compile(r"\b[A-Za-z]{5}\d{4}[A-Za-z]\b"),  # PAN shape
    re.compile(r"\b\d{2}[A-Za-z]{5}\d{4}[A-Za-z]\d[A-Za-z0-9][A-Za-z0-9]\b"),  # GSTIN shape
    re.compile(r"\b[A-Za-z]{4}0[A-Za-z0-9]{6}\b"),  # IFSC shape
    re.compile(r"[^\s@]+@[^\s@]+\.[^\s@]+"),  # e-mail shape
)


class AuditError(Exception):
    """Base class for audit errors."""


class AuditSchemaError(AuditError, ValueError):
    """An event or stored entry does not satisfy the allowlisted schema. Never echoes values."""


class AuditCorruptError(AuditError):
    """The log cannot be safely appended to (unusable tail, unsafe file)."""


# ------------------------------------------------------------------ canonical form and hashing


def canonical_bytes(obj: Mapping[str, Any]) -> bytes:
    """Canonical serialisation: sorted keys, compact separators, UTF-8, no NaN."""
    return json.dumps(
        obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def _hash_body(body: Mapping[str, Any]) -> str:
    return hashlib.sha256(_DOMAIN + canonical_bytes(body)).hexdigest()


# ------------------------------------------------------------------ validation


def _forbidden_name(name: str) -> bool:
    lowered = name.lower()
    compact = lowered.replace("_", "").replace("-", "")
    if any(bad in compact for bad in _FORBIDDEN_COMPACT):
        return True
    return any(part in _FORBIDDEN_SEGMENTS for part in re.split(r"[_\-.]", lowered))


def _check_field_name(name: object, allowed: frozenset[str]) -> None:
    if not isinstance(name, str):
        raise AuditSchemaError("field names must be strings")
    if name in _RESERVED_FIELDS and allowed is _CALLER_FIELDS:
        raise AuditSchemaError("event sets a field that the chain manages")
    if name in allowed:
        return
    if _forbidden_name(name):
        raise AuditSchemaError("event contains a forbidden field name")
    raise AuditSchemaError("event contains a field that is not allowed")


def _text(value: object, pattern: re.Pattern[str], what: str) -> str:
    if not isinstance(value, str) or pattern.fullmatch(value) is None:
        raise AuditSchemaError(f"invalid {what}")
    return value


def _object_hashes(value: object) -> dict[str, str]:
    if not isinstance(value, Mapping) or len(value) > MAX_OBJECT_HASHES:
        raise AuditSchemaError("invalid object_hashes")
    out: dict[str, str] = {}
    for name, digest in value.items():
        if not isinstance(name, str) or _NAME_RE.fullmatch(name) is None:
            raise AuditSchemaError("invalid object hash name")
        if _forbidden_name(name):
            raise AuditSchemaError("forbidden object hash name")
        out[name] = _text(digest, _HASH_RE, "object hash")
    return out


def _reason(value: object) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > MAX_REASON_CHARS
        or value != value.strip()
        or not value.isprintable()
    ):
        raise AuditSchemaError("invalid override_reason")
    if any(pattern.search(value) for pattern in _SENSITIVE_REASON):
        raise AuditSchemaError("override_reason looks like it contains an identifier")
    return value


def check_override_reason(value: object) -> str:
    """Raise ``AuditSchemaError`` unless ``value`` is acceptable as an ``override_reason``."""
    return _reason(value)


def _validated_event(event: Mapping[str, object], allowed: frozenset[str]) -> dict[str, Any]:
    """Validate caller-controlled fields and return them with every optional field present."""
    if not isinstance(event, Mapping):
        raise AuditSchemaError("event must be a mapping")
    for name in event:
        _check_field_name(name, allowed)
    if "actor" not in event or "action" not in event:
        raise AuditSchemaError("actor and action are required")
    job_id = event.get("job_id")
    reason = event.get("override_reason")
    outcome = event.get("outcome")
    if outcome is not None and (not isinstance(outcome, str) or outcome not in _OUTCOMES):
        raise AuditSchemaError("invalid outcome")
    return {
        "actor": _text(event["actor"], _ACTOR_RE, "actor"),
        "action": _text(event["action"], _ACTION_RE, "action"),
        "job_id": None if job_id is None else _text(job_id, _JOB_RE, "job_id"),
        "object_hashes": _object_hashes(event.get("object_hashes", {})),
        "override_reason": None if reason is None else _reason(reason),
        "outcome": outcome,
    }


# ------------------------------------------------------------------ entries


@dataclass(frozen=True, slots=True)
class AuditEntry:
    seq: int
    ts: str
    actor: str
    action: str
    job_id: str | None
    object_hashes: Mapping[str, str]
    override_reason: str | None
    outcome: str | None
    prev_hash: str
    entry_hash: str

    def body(self) -> dict[str, Any]:
        """Every stored field except ``entry_hash`` (the input of the hash)."""
        return {
            "seq": self.seq,
            "ts": self.ts,
            "actor": self.actor,
            "action": self.action,
            "job_id": self.job_id,
            "object_hashes": dict(self.object_hashes),
            "override_reason": self.override_reason,
            "outcome": self.outcome,
            "prev_hash": self.prev_hash,
        }

    def line(self) -> bytes:
        """The exact bytes stored for this entry, including the trailing newline."""
        return canonical_bytes({**self.body(), "entry_hash": self.entry_hash}) + b"\n"


def _make_entry(fields: dict[str, Any], seq: int, ts: str, prev_hash: str) -> AuditEntry:
    body = {**fields, "seq": seq, "ts": ts, "prev_hash": prev_hash}
    return AuditEntry(entry_hash=_hash_body(body), **body)


def _entry_from_stored(raw: object) -> AuditEntry:
    """Parse and fully validate a stored entry; raises AuditSchemaError."""
    if not isinstance(raw, dict) or set(raw) != _STORED_FIELDS:
        raise AuditSchemaError("stored entry has the wrong set of fields")
    seq = raw["seq"]
    if isinstance(seq, bool) or not isinstance(seq, int) or seq < 0:
        raise AuditSchemaError("invalid seq")
    fields = _validated_event({k: raw[k] for k in _CALLER_FIELDS}, _CALLER_FIELDS)
    return AuditEntry(
        seq=seq,
        ts=_text(raw["ts"], _TS_RE, "timestamp"),
        prev_hash=_text(raw["prev_hash"], _HASH_RE, "prev_hash"),
        entry_hash=_text(raw["entry_hash"], _HASH_RE, "entry_hash"),
        **fields,
    )


def _reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate key")
        out[key] = value
    return out


def _reject_constant(_: str) -> None:
    raise ValueError("non-finite number")


def _parse_line(line: bytes) -> AuditEntry:
    """Parse one stored line (without newline). Raises ValueError or AuditSchemaError."""
    text = line.decode("utf-8")  # strict: invalid UTF-8 raises UnicodeDecodeError (a ValueError)
    raw = json.loads(text, object_pairs_hook=_reject_duplicates, parse_constant=_reject_constant)
    return _entry_from_stored(raw)


# ------------------------------------------------------------------ head export


@dataclass(frozen=True, slots=True)
class HeadExport:
    """Entry count and head hash. Store a copy OFF this machine to detect truncation."""

    entries: int
    head_hash: str

    def to_text(self) -> str:
        return f"articlaw-audit-head-v1 entries={self.entries} head={self.head_hash}\n"

    @classmethod
    def from_text(cls, text: str) -> HeadExport:
        match = _HEAD_RE.fullmatch(text)
        if match is None:
            raise AuditSchemaError("not a head export")
        return cls(entries=int(match[1]), head_hash=match[2])


def write_head_export(head: HeadExport, destination: Path | str) -> None:
    """Write ``head`` to ``destination`` atomically (temp file, fsync, rename), mode 0600.

    ``destination`` should be a location that is NOT on the same machine's workspace (a USB
    drive, a mail attachment, a cloud note): a head kept next to the log protects nothing against
    someone who can rewrite both. Refuses to overwrite a symbolic link.
    """
    target = Path(destination)
    if target.is_symlink():
        raise AuditCorruptError("head export destination is a symbolic link")
    if not target.parent.is_dir():
        raise AuditCorruptError("head export directory does not exist")
    temp = target.with_name(target.name + ".tmp")
    fd = os.open(
        temp,
        os.O_WRONLY
        | os.O_CREAT
        | os.O_TRUNC
        | getattr(os, "O_BINARY", 0)
        | getattr(os, "O_NOFOLLOW", 0),
        0o600,
    )
    try:
        _write_all(fd, head.to_text().encode("ascii"))
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(temp, target)
    _fsync_directory(target.parent)


def read_head_export(source: Path | str) -> HeadExport:
    """Read a head export file. Raises ``AuditSchemaError`` if it is not a valid export."""
    data = Path(source).read_bytes()
    if len(data) > 256:
        raise AuditSchemaError("not a head export")
    try:
        return HeadExport.from_text(data.decode("ascii"))
    except UnicodeDecodeError:
        raise AuditSchemaError("not a head export") from None


# ------------------------------------------------------------------ verification


class VerifyFailure(Enum):
    MALFORMED_LINE = "MALFORMED_LINE"
    SCHEMA_VIOLATION = "SCHEMA_VIOLATION"
    NON_CANONICAL = "NON_CANONICAL"
    BAD_SEQUENCE = "BAD_SEQUENCE"
    BROKEN_LINK = "BROKEN_LINK"
    HASH_MISMATCH = "HASH_MISMATCH"
    INCOMPLETE_FINAL_LINE = "INCOMPLETE_FINAL_LINE"
    LINE_TOO_LONG = "LINE_TOO_LONG"
    TRUNCATED = "TRUNCATED"
    HEAD_MISMATCH = "HEAD_MISMATCH"
    NOT_A_REGULAR_FILE = "NOT_A_REGULAR_FILE"


@dataclass(frozen=True, slots=True)
class VerifyResult:
    ok: bool
    entries: int  # number of entries verified before any failure
    head_hash: str  # hash of the last verified entry (genesis when none)
    failure: VerifyFailure | None = None
    failed_at: int | None = None  # zero-based line / sequence index where it failed
    recorded: bool = False  # True when this result was itself written to the log


def _open_fd(path: Path, *, create: bool, readonly: bool = False) -> int:
    """Open the log. ``readonly`` is used by verification, which must never be able to write."""
    extra = getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    if readonly:
        fd = os.open(path, os.O_RDONLY | extra)
    else:
        flags = os.O_RDWR | os.O_APPEND | extra
        if create:
            flags |= os.O_CREAT
        fd = os.open(path, flags, 0o600)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise AuditCorruptError("audit log path is not a regular file")
    if not readonly and sys.platform != "win32":
        mode = stat.S_IMODE(os.fstat(fd).st_mode)
        if mode & 0o077:  # a log made earlier with broader rights: tighten, best effort
            with contextlib.suppress(OSError):
                os.fchmod(fd, 0o600)
    return fd


_THREAD_LOCK = threading.Lock()  # fcntl.flock is per open file; this orders threads in one process


@contextmanager
def _locked(fd: int, *, shared: bool = False) -> Iterator[None]:
    with _THREAD_LOCK:
        if sys.platform == "win32":  # pragma: no cover  (Windows is not validated yet, T-020)
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            fcntl.flock(fd, fcntl.LOCK_SH if shared else fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)


def _failure(kind: VerifyFailure, count: int, prev: str) -> VerifyResult:
    return VerifyResult(False, count, prev, kind, count)


def _verify_fd(
    fd: int, expected: HeadExport | None, collect: list[AuditEntry] | None = None
) -> VerifyResult:
    """Verify the whole chain from an already locked descriptor.

    When ``collect`` is given, every verified entry is appended to it (used by ``iter_entries``).
    """
    os.lseek(fd, 0, os.SEEK_SET)
    prev = GENESIS_HASH
    count = 0
    at_expected: str | None = GENESIS_HASH if expected and expected.entries == 0 else None
    with os.fdopen(os.dup(fd), "rb") as handle:
        while True:
            line = handle.readline(MAX_LINE_BYTES + 2)
            if not line:
                break

            if not line.endswith(b"\n"):
                kind = (
                    VerifyFailure.LINE_TOO_LONG
                    if len(line) > MAX_LINE_BYTES
                    else VerifyFailure.INCOMPLETE_FINAL_LINE
                )
                return _failure(kind, count, prev)
            body = line[:-1]
            if len(body) > MAX_LINE_BYTES:
                return _failure(VerifyFailure.LINE_TOO_LONG, count, prev)
            try:
                entry = _parse_line(body)
            except AuditSchemaError:
                return _failure(VerifyFailure.SCHEMA_VIOLATION, count, prev)
            except ValueError:  # includes JSON and UTF-8 errors
                return _failure(VerifyFailure.MALFORMED_LINE, count, prev)
            if entry.line() != line:
                return _failure(VerifyFailure.NON_CANONICAL, count, prev)
            if entry.seq != count:
                return _failure(VerifyFailure.BAD_SEQUENCE, count, prev)
            if entry.prev_hash != prev:
                return _failure(VerifyFailure.BROKEN_LINK, count, prev)
            if _hash_body(entry.body()) != entry.entry_hash:
                return _failure(VerifyFailure.HASH_MISMATCH, count, prev)
            prev = entry.entry_hash
            count += 1
            if collect is not None:
                collect.append(entry)
            if expected and count == expected.entries:
                at_expected = prev
    if expected is not None:
        if count < expected.entries:
            return VerifyResult(False, count, prev, VerifyFailure.TRUNCATED, count)
        if at_expected != expected.head_hash:
            return VerifyResult(False, count, prev, VerifyFailure.HEAD_MISMATCH, expected.entries)
    return VerifyResult(True, count, prev)


def verify_chain(path: Path | str, expected: HeadExport | None = None) -> VerifyResult:
    """Verify every entry of the log at ``path`` (read only; does not write an audit event).

    Detects edited, deleted, inserted, duplicated and reordered entries, malformed or non-canonical
    lines, schema violations and an incomplete final line. Detects truncation and a rewritten
    history only when ``expected`` (a head exported earlier, ideally stored off this machine) is
    given. A missing file is an empty log, unless ``expected`` says entries should exist.

    READ ONLY: the file is opened read-only under a shared lock; this function cannot write.
    It does not append the result to the log; ``AuditLog.verify_and_record`` does that, and only
    when the stored chain is intact (a compromised chain cannot reliably record its own failure).
    """
    try:
        fd = _open_fd(Path(path), create=False, readonly=True)
    except FileNotFoundError:
        if expected is not None and expected.entries > 0:
            return VerifyResult(False, 0, GENESIS_HASH, VerifyFailure.TRUNCATED, 0)
        return VerifyResult(True, 0, GENESIS_HASH)
    except AuditCorruptError:
        return VerifyResult(False, 0, GENESIS_HASH, VerifyFailure.NOT_A_REGULAR_FILE, 0)
    except OSError:  # for example a symbolic link refused with O_NOFOLLOW
        return VerifyResult(False, 0, GENESIS_HASH, VerifyFailure.NOT_A_REGULAR_FILE, 0)
    try:
        with _locked(fd, shared=True):  # read only: never writes, never repairs
            return _verify_fd(fd, expected)
    finally:
        os.close(fd)


# ------------------------------------------------------------------ the log


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _timestamp(moment: datetime) -> str:
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise AuditSchemaError("clock must return an aware datetime")
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


# Failures that _verify_fd can only report after the WHOLE chain was read and found intact:
# they compare the intact chain with an exported head. Every other failure means the stored
# chain itself is damaged, and nothing may be appended to it.
_CHAIN_INTACT_KINDS: Final = frozenset({VerifyFailure.TRUNCATED, VerifyFailure.HEAD_MISMATCH})


def _refuse_damaged(result: VerifyResult) -> AuditCorruptError:
    kind = result.failure.value.lower().replace("_", " ") if result.failure else "unknown"
    return AuditCorruptError(
        f"audit chain failed verification ({kind} at entry {result.failed_at}); "
        "refusing to append; nothing was written and the log was not repaired"
    )


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        view = view[written:]


class AuditLog:
    """Handle on one audit log file. Cheap to create; the file is made on first append."""

    def __init__(self, path: Path | str, *, clock: Callable[[], datetime] | None = None) -> None:
        self._path = Path(path)
        self._clock = clock or _utc_now

    @property
    def path(self) -> Path:
        return self._path

    def append(self, event: Mapping[str, object]) -> AuditEntry:
        """Validate ``event`` against the allowlist and append it. Writes nothing on error."""
        fields = _validated_event(event, _CALLER_FIELDS)
        ts = _timestamp(self._clock())
        if not self._path.parent.is_dir():
            raise AuditCorruptError("audit log directory does not exist")
        existed = self._path.exists()
        fd = _open_fd(self._path, create=True)
        try:
            with _locked(fd):
                # Verify the WHOLE chain under the same lock that guards the write, so the
                # chain that was checked is the chain that is extended.
                chain = _verify_fd(fd, None)
                if not chain.ok:
                    raise _refuse_damaged(chain)
                entry = _make_entry(fields, chain.entries, ts, chain.head_hash)
                line = entry.line()
                if len(line) > MAX_LINE_BYTES:
                    raise AuditSchemaError("event is too large")
                _write_all(fd, line)
                os.fsync(fd)
        finally:
            os.close(fd)
        if not existed:
            _fsync_directory(self._path.parent)
        return entry

    def verify(self, expected: HeadExport | None = None) -> VerifyResult:
        """Verify the chain (read only)."""
        return verify_chain(self._path, expected)

    def verify_and_record(
        self, expected: HeadExport | None = None, *, actor: str = "system"
    ) -> VerifyResult:
        """Verify the chain and append the result as an ``audit.verify`` event.

        Verification and append happen under one lock, so nothing can change the file between
        them. If the stored chain is itself damaged, NOTHING is appended (the log is never
        extended or repaired past damage) and ``recorded`` is False: the caller must surface the
        failure. A truncation or head mismatch against ``expected`` leaves the stored chain
        intact, so that result is recorded.
        """
        _validated_event({"actor": actor, "action": "audit.verify"}, _CALLER_FIELDS)
        ts = _timestamp(self._clock())
        if not self._path.parent.is_dir():
            raise AuditCorruptError("audit log directory does not exist")
        existed = self._path.exists()
        fd = _open_fd(self._path, create=True)
        try:
            with _locked(fd):
                result = _verify_fd(fd, expected)
                if not result.ok and result.failure not in _CHAIN_INTACT_KINDS:
                    return result
                entry = _make_entry(
                    {
                        "actor": actor,
                        "action": "audit.verify",
                        "job_id": None,
                        "object_hashes": {"chain_head": result.head_hash},
                        "override_reason": None,
                        "outcome": "ok" if result.ok else "failed",
                    },
                    result.entries,
                    ts,
                    result.head_hash,
                )
                _write_all(fd, entry.line())
                os.fsync(fd)
        finally:
            os.close(fd)
        if not existed:
            _fsync_directory(self._path.parent)
        return replace(result, recorded=True)

    def iter_entries(self) -> AuditSnapshot:
        """Return every entry of a fully verified chain. READ ONLY; never writes or repairs.

        Opens the file read-only under a shared lock and verifies the whole chain first. A missing
        file is an empty log. Any damage raises ``AuditCorruptError`` (nothing is returned from a
        chain that does not verify).
        """
        try:
            fd = _open_fd(self._path, create=False, readonly=True)
        except FileNotFoundError:
            return AuditSnapshot((), GENESIS_HASH, -1)
        except (AuditCorruptError, OSError) as exc:
            raise AuditCorruptError("audit log is not readable") from exc
        try:
            with _locked(fd, shared=True):
                entries: list[AuditEntry] = []
                result = _verify_fd(fd, None, entries)
        finally:
            os.close(fd)
        if not result.ok:
            raise _refuse_damaged(result)
        return AuditSnapshot(tuple(entries), result.head_hash, result.entries - 1)

    def export_head(self) -> HeadExport:
        """Entry count and head hash of a verified chain, to be stored off this machine."""
        result = self.verify()
        if not result.ok:
            raise AuditCorruptError("refusing to export the head of a log that fails verification")
        return HeadExport(entries=result.entries, head_hash=result.head_hash)


@dataclass(frozen=True, slots=True)
class AuditSnapshot:
    """Immutable, fully verified view of the log at one moment (T-006A)."""

    entries: tuple[AuditEntry, ...]
    head_hash: str  # hash of the last entry (genesis when empty)
    head_seq: int  # sequence of the last entry (-1 when empty)


@dataclass(frozen=True, slots=True)
class LaunchCheck:
    """Outcome of the start-up verification. The application must not start normal work, and
    must show the failure to the owner, unless ``ok`` is True."""

    ok: bool
    result: VerifyResult
    head_checked: bool  # False when no externally stored head was available to compare with
    recorded: bool  # the result was appended to the log (only possible when the chain is intact)


def launch_check(
    log: AuditLog, head_export_path: Path | str | None = None, *, actor: str = "system"
) -> LaunchCheck:
    """Verify the audit chain at application start (MS 4.5) and audit the result.

    If ``head_export_path`` names an existing head export, the chain is also compared with it, so
    truncation of the final entries is detected. With no head file, only internal consistency is
    checked and ``head_checked`` is False: the caller should warn the owner. An unreadable or
    invalid head file is a FAILURE (it is never treated as "no head").

    A compromised chain is not appended to (it cannot reliably audit its own failure): ``ok`` is
    False, ``recorded`` is False, and the caller must surface the failure by another route.
    """
    expected: HeadExport | None = None
    if head_export_path is not None and Path(head_export_path).exists():
        try:
            expected = read_head_export(head_export_path)
        except (AuditSchemaError, OSError):
            result = VerifyResult(False, 0, GENESIS_HASH, VerifyFailure.HEAD_MISMATCH, 0)
            return LaunchCheck(False, result, head_checked=False, recorded=False)
    result = log.verify_and_record(expected, actor=actor)
    return LaunchCheck(
        ok=result.ok, result=result, head_checked=expected is not None, recorded=result.recorded
    )


def _fsync_directory(directory: Path) -> None:
    if sys.platform == "win32":  # pragma: no cover
        return
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)
