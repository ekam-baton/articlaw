"""Ingest one PDF into an existing job (T-008, design record sections 5 and 7).

Order: stream to ``scratch/`` while hashing, verify, inspect in a separate process, publish to the
content-addressed ``input/<sha256>.pdf``, persist the directory entries (POSIX), then one atomic,
audit-first ``JobStore.ingest_job``. Recovery is calling ``ingest_pdf`` again with the same bytes.
No function here takes a filesystem path or a file name as a location.
"""

from __future__ import annotations

import hashlib
import os
import secrets
from contextlib import suppress
from typing import BinaryIO, Final

from core.ingest.errors import (
    AlreadyIngested,
    EmptyFile,
    FileTooLarge,
    IngestError,
    IngestStorageError,
    InvalidIngestConfig,
    JobNotIngestable,
    NotAPdf,
)
from core.ingest.limits import IngestConfig
from core.ingest.names import validate_upload_name
from core.ingest.paths import GuardedDir, check_staged_file, guarded_dir
from core.ingest.probe import run_probe
from core.ingest.secret import PdfPassword
from core.job_store import (
    ACTORS,
    InputNotFound,
    InputRecord,
    InputUnavailable,
    InputView,
    InvalidJobRequest,
    JobStore,
)
from core.state_machine import IllegalTransition, JobState

__all__ = ["ingest_pdf", "verify_staged_input"]

CHUNK: Final = 1024 * 1024


def copy_and_hash(source: BinaryIO, target: BinaryIO, max_bytes: int) -> tuple[str, int]:
    """Copy with the size cap enforced as bytes arrive; no declared length is ever trusted."""
    digest = hashlib.sha256()
    size = 0
    while True:
        chunk = source.read(CHUNK)
        if not chunk:
            break
        size += len(chunk)
        if size > max_bytes:
            raise FileTooLarge()
        digest.update(chunk)
        target.write(chunk)
    if size == 0:
        raise EmptyFile()
    target.flush()
    os.fsync(target.fileno())
    return digest.hexdigest(), size


def _hash_of(handle: BinaryIO) -> str:
    handle.seek(0)
    digest = hashlib.sha256()
    while chunk := handle.read(CHUNK):
        digest.update(chunk)
    return digest.hexdigest()


def _check_bytes(handle: BinaryIO, size: int) -> None:
    """Checks that need no PDF parser (tier 1)."""
    handle.seek(0)
    head = handle.read(1024)
    handle.seek(max(0, size - 1024))
    if b"%PDF-" not in head or b"%%EOF" not in handle.read(1024):
        raise NotAPdf()


def _publish(scratch: GuardedDir, part: str, target: GuardedDir, sha: str) -> None:
    name = sha + ".pdf"
    if target.regular_file(name) is not None:
        with target.open_read(name) as existing:
            if _hash_of(existing) == sha:
                return  # identical content is already there; the caller removes the part
    scratch.publish(part, target, name)


class _Seen:
    """What a rejection event may name: the input hash, once it is known."""

    sha: str | None = None


def ingest_pdf(
    store: JobStore,
    job_id: str,
    source: BinaryIO,
    *,
    config: IngestConfig,
    password: PdfPassword | None = None,
    upload_name: str | None = None,
    actor: str = "worker",
) -> InputView:
    """Validate, stage and record one PDF. One password attempt; no attempt limit is claimed.

    ``password`` is cleared before returning. A rejected input of an existing job is audited with
    hashes only and leaves the job unchanged. ``upload_name`` is validated and then dropped.
    """
    seen = _Seen()
    try:
        if actor not in ACTORS:
            raise InvalidJobRequest("actor must be worker, owner or system")
        _check_same_workspace(store, config)
        job = store.get_job(job_id)  # unknown job: nothing is written anywhere
        try:
            if upload_name is not None:
                validate_upload_name(upload_name)
            return _ingest(store, job_id, job.state, source, config, password, actor, seen)
        except IngestError as exc:
            if exc.rejects_input:
                store.record_ingest_rejection(
                    job_id, code=exc.code, actor=actor, input_sha256=seen.sha
                )
            raise
    finally:
        if password is not None:
            password.clear()


def _check_same_workspace(store: JobStore, config: IngestConfig) -> None:
    """``get_input`` looks for the file in the store's workspace, so staging must use it too."""
    try:
        same = os.path.samefile(store.workspace, config.workspace_root)
    except OSError:
        same = False
    if not same:
        raise InvalidIngestConfig("the job store and the configuration name different workspaces")


def _recorded(store: JobStore, job_id: str) -> InputView | None:
    try:
        return store._recorded_input(job_id)  # the file may be lost; this call can repair it
    except InputNotFound:
        return None


def _ingest(
    store: JobStore,
    job_id: str,
    state: JobState,
    source: BinaryIO,
    config: IngestConfig,
    password: PdfPassword | None,
    actor: str,
    seen: _Seen,
) -> InputView:
    existing = _recorded(store, job_id)
    if existing is None and state is not JobState.CREATED:
        raise JobNotIngestable()
    try:
        record = _stage(job_id, source, config, password, existing, seen)
    except OSError:
        # from None: an OS error message can name a path
        raise IngestStorageError() from None
    key = f"ingest-{job_id}-{record.input_sha256[:16]}"
    try:
        store.ingest_job(job_id, record, key=key, actor=actor)
    except IllegalTransition:  # another writer moved the job while this input was being staged
        winner = _recorded(store, job_id)
        if winner is None:
            raise JobNotIngestable() from None
        raise AlreadyIngested() from None
    return _usable_input(store, job_id)


def _usable_input(store: JobStore, job_id: str) -> InputView:
    try:
        return store.get_input(job_id)
    except InputUnavailable:
        raise IngestStorageError() from None


def _stage(
    job_id: str,
    source: BinaryIO,
    config: IngestConfig,
    password: PdfPassword | None,
    existing: InputView | None,
    seen: _Seen,
) -> InputRecord:
    """Everything before the commit. Repeatable; no state refers to the file yet."""
    limits = config.limits
    made_input: list[bool] = []
    made_scratch: list[bool] = []
    root = config.workspace_root
    with (
        guarded_dir(root, "jobs", job_id, "input", create=True, created=made_input) as inputs,
        guarded_dir(root, "jobs", job_id, "scratch", create=True, created=made_scratch) as temp,
    ):
        workspace, jobs, job_dir, input_dir = inputs
        scratch = temp[-1]
        part = secrets.token_hex(16) + ".part"
        try:
            with scratch.create(part) as handle:
                sha, size = copy_and_hash(source, handle, limits.max_bytes)
                if _hash_of(handle) != sha:
                    raise IngestStorageError()
                seen.sha = sha
                if existing is not None and existing.input_sha256 != sha:
                    raise AlreadyIngested()
                _check_bytes(handle, size)
            facts = run_probe(scratch.path / part, limits, password)
            _publish(scratch, part, input_dir, sha)
            # Durability order (POSIX): entries reach disk before the database can commit.
            jobs_made, job_made, input_made = made_input
            input_dir.fsync()
            if input_made or made_scratch[-1]:
                job_dir.fsync()
            if job_made:
                jobs.fsync()
            if jobs_made:
                workspace.fsync()
        finally:
            with suppress(OSError):
                if scratch.lstat(part) is not None:
                    scratch.unlink(part)
    return InputRecord(sha, size, facts.page_count, facts.encryption)


def verify_staged_input(config: IngestConfig, view: InputView) -> None:
    """Re-check ``input/<sha256>.pdf``; raise ``IngestStorageError`` if absent or different.
    A later task must call this again immediately before reading the file."""
    record = InputRecord(view.input_sha256, view.size_bytes, view.page_count, view.encryption)
    check_staged_file(config.workspace_root, view.job_id, record.input_sha256, record.size_bytes)
