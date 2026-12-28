"""T-009 extraction supervisor: one isolated worker, one atomic JobStore commit.

The supervisor owns the JobStore and audit log; the worker is a separate process that only
reads the staged PDF and returns a complete result. A worker timeout or crash is committed as
a complete all-UNUSABLE page set and a FAILED job, never as a partial extraction. The commit
is audit-first and single-transaction. This is process isolation for wall-clock and crash
containment, not a sandbox: no memory cap, network isolation or Windows Job Object is claimed.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Iterable
from contextlib import suppress
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, cast

from core.ingest.secret import PdfPassword
from core.job_store import (
    InputView,
    JobReason,
    JobStore,
    JobView,
    PageCommit,
    PayloadCommit,
    _check_job_id,
)
from core.pdf.errors import OutputLimitExceeded, PageCountMismatch
from core.pdf.limits import ExtractionLimits, validate_extraction_limits
from core.pdf.locks import JobLock
from core.pdf.models import ExtractionResult
from core.pdf.payload import dump_extraction
from core.state_machine import IdempotencyConflict, IllegalTransition, JobState


class WorkerFailure(Exception):
    """A typed supervisor-side worker failure with the job reason to commit."""

    def __init__(self, reason_code: str, job_reason: JobReason) -> None:
        self.reason_code = reason_code
        self.job_reason = job_reason
        super().__init__(reason_code)


class WorkerCleanupError(Exception):
    """A job work root could not be removed; inspect ``work_root`` for the location."""

    def __init__(self, work_root: Path, reason: OSError) -> None:
        self.work_root = work_root
        self.reason = reason
        super().__init__("worker scratch cleanup failed")


_WORKER_ROOT_RE = re.compile(r"^t009-worker-[0-9a-f]{32}$")


_ACTIVE_JOB_ROOTS: dict[str, set[Path]] = {}
_ACTIVE_REGISTRY_LOCK = threading.Lock()


def _register_active_root(job_id: str, work_root: Path) -> None:
    with _ACTIVE_REGISTRY_LOCK:
        _ACTIVE_JOB_ROOTS.setdefault(job_id, set()).add(work_root)


def _unregister_active_root(job_id: str, work_root: Path) -> None:
    with _ACTIVE_REGISTRY_LOCK:
        roots = _ACTIVE_JOB_ROOTS.get(job_id)
        if roots is None:
            return
        roots.discard(work_root)
        if not roots:
            _ACTIVE_JOB_ROOTS.pop(job_id, None)


def _cleanup_work_root(
    root: Path | None,
    job_id: str,
    active_roots: set[Path],
) -> WorkerCleanupError | None:
    if root is None:
        return None
    error = _remove_work_root(root)
    active_roots.discard(root)
    _unregister_active_root(job_id, root)
    return error


def _remove_work_root(work_root: Path) -> WorkerCleanupError | None:
    """Remove a worker work root, returning a typed error instead of ignoring failures."""
    try:
        shutil.rmtree(work_root)
    except FileNotFoundError:
        return None
    except OSError as exc:
        return WorkerCleanupError(work_root, exc)
    return None


@dataclass(frozen=True, slots=True)
class ExtractionOutcome:
    """The outcome of one extraction attempt, including a committed failure."""

    job_id: str
    result: ExtractionResult | None
    job: JobView
    cleanup_error: WorkerCleanupError | None = None


@dataclass(frozen=True, slots=True)
class ScratchReconciliationResult:
    """Result of removing leftover per-job worker work roots."""

    removed: tuple[Path, ...] = ()
    errors: tuple[WorkerCleanupError, ...] = ()
    skipped: tuple[Path, ...] = ()


def _skipped_worker_roots(scratch: Path) -> ScratchReconciliationResult:
    try:
        children = list(scratch.iterdir())
    except FileNotFoundError:
        return ScratchReconciliationResult()
    except OSError as exc:
        return ScratchReconciliationResult(errors=(WorkerCleanupError(scratch, exc),))
    skipped_roots = tuple(
        child for child in children if child.is_dir() and _WORKER_ROOT_RE.fullmatch(child.name)
    )
    return ScratchReconciliationResult((), (), skipped_roots)


def _reconcile_job_scratch_locked(
    store: JobStore,
    job_id: str,
    *,
    active_work_roots: Iterable[Path],
    hold_seconds: float = 0.0,
) -> ScratchReconciliationResult:
    """Remove abandoned worker work roots while holding both locks.

    The job lock is held by the supervisor and the worker lock by the worker. The
    job lock is acquired first so a live supervisor (including one whose worker is
    still starting) always wins and no root is removed while it is running. Both
    must be free before a root can be removed. ``hold_seconds`` is a test-only
    delay after acquiring both locks before cleanup; the public entry point uses
    zero so production cleanup starts immediately.
    """
    job_id = _check_job_id(job_id)
    jobs_root = store.workspace / "jobs"
    scratch = jobs_root / job_id / "scratch"
    try:
        jobs_root_resolved = jobs_root.resolve(strict=False)
        scratch_resolved = scratch.resolve(strict=False)
    except OSError as exc:
        return ScratchReconciliationResult(errors=(WorkerCleanupError(scratch, exc),))
    if not scratch_resolved.is_relative_to(jobs_root_resolved):
        return ScratchReconciliationResult(
            errors=(WorkerCleanupError(scratch, OSError("scratch path escapes jobs directory")),)
        )
    active = {Path(root).resolve() for root in active_work_roots}
    with _ACTIVE_REGISTRY_LOCK:
        active.update(Path(root).resolve() for root in _ACTIVE_JOB_ROOTS.get(job_id, ()))

    job_dir = jobs_root / job_id
    job_lock = JobLock(job_dir / "active.lock")
    if not job_lock.acquire():
        # A supervisor is still running; delete nothing.
        return _skipped_worker_roots(scratch)
    try:
        worker_lock = JobLock(job_dir / "worker.lock")
        if not worker_lock.acquire():
            # A worker is still alive even if its supervisor died; delete nothing.
            return _skipped_worker_roots(scratch)
        try:
            if hold_seconds > 0:
                time.sleep(hold_seconds)
            try:
                children = list(scratch.iterdir())
            except FileNotFoundError:
                return ScratchReconciliationResult()
            except OSError as exc:
                return ScratchReconciliationResult(errors=(WorkerCleanupError(scratch, exc),))
            removed: list[Path] = []
            skipped: list[Path] = []
            errors: list[WorkerCleanupError] = []
            for child in children:
                if not (child.is_dir() and _WORKER_ROOT_RE.fullmatch(child.name)):
                    continue
                try:
                    child_resolved = child.resolve(strict=False)
                except OSError as exc:
                    errors.append(WorkerCleanupError(child, exc))
                    continue
                if child_resolved in active:
                    skipped.append(child)
                    continue
                error = _remove_work_root(child)
                if error is None:
                    removed.append(child)
                else:
                    errors.append(error)
            return ScratchReconciliationResult(tuple(removed), tuple(errors), tuple(skipped))
        finally:
            worker_lock.release()
    finally:
        job_lock.release()


def reconcile_job_scratch(
    store: JobStore,
    job_id: str,
    *,
    active_work_roots: Iterable[Path],
) -> ScratchReconciliationResult:
    """Remove abandoned worker work roots for one job, skipping active roots.

    The job ID is validated with JobStore's rules, the resolved scratch path must stay
    under the workspace jobs directory, and a job held by a live supervisor is skipped
    rather than cleaned. Roots in ``active_work_roots`` are skipped rather than deleted.
    """
    return _reconcile_job_scratch_locked(
        store,
        job_id,
        active_work_roots=active_work_roots,
    )


def _failure_from_error(error: object) -> WorkerFailure:
    if not isinstance(error, dict):
        return WorkerFailure("worker_crashed", JobReason.WORKER_INTERRUPTED)
    reason = error.get("reason")
    if not isinstance(reason, str) or not reason:
        return WorkerFailure("worker_crashed", JobReason.WORKER_INTERRUPTED)
    if reason in {"timeout", "worker_crashed", "worker_deadline"}:
        return WorkerFailure(reason, JobReason.WORKER_INTERRUPTED)
    if reason in {
        "output_limit_exceeded",
        "page_count_mismatch",
        "dependency_unavailable",
        "extraction_failed",
        "input_unavailable",
        "configuration_error",
    }:
        return WorkerFailure(reason, JobReason.STAGE_ERROR)
    return WorkerFailure("worker_crashed", JobReason.WORKER_INTERRUPTED)


def _parse_worker_result(stdout: str) -> dict[str, object] | None:
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _error_payload(payload: dict[str, object]) -> dict[str, object] | None:
    if payload.get("status") != "error":
        return None
    error = payload.get("error")
    if isinstance(error, dict):
        return error
    return {
        key: payload[key]
        for key in ("reason", "type", "limit_name", "actual", "maximum")
        if key in payload
    }


def _result_from_payload(
    payload: dict[str, object],
    view: InputView,
    limits: ExtractionLimits,
) -> tuple[ExtractionResult | None, WorkerFailure | None]:
    error = _error_payload(payload)
    if error is not None:
        return None, _failure_from_error(error)
    try:
        result = ExtractionResult.from_dict(cast(dict[str, Any], payload["result"]))
        validate_extraction_limits(result, view.size_bytes, limits)
        if result.input_sha256 != view.input_sha256 or result.page_count != view.page_count:
            return None, WorkerFailure("page_count_mismatch", JobReason.STAGE_ERROR)
        return result, None
    except OutputLimitExceeded:
        return None, WorkerFailure("output_limit_exceeded", JobReason.STAGE_ERROR)
    except PageCountMismatch:
        return None, WorkerFailure("page_count_mismatch", JobReason.STAGE_ERROR)
    except (KeyError, TypeError, ValueError):
        return None, WorkerFailure("worker_crashed", JobReason.WORKER_INTERRUPTED)


class PdfExtractionSupervisor:
    """Run one extraction in a child process and commit it atomically.

    ``timeout`` is a wall-clock deadline for the whole worker process. The worker is started
    with the staged input path, hash, size, page count and limits, plus a matching worker
    deadline and attempt marker; the worker enforces the deadline with a watchdog and verifies
    the marker after acquiring its lock, exiting without extracting if the work root was
    cleaned before the lock was taken. The supervisor validates the result, maps any worker
    failure to a complete all-UNUSABLE page set, and calls ``JobStore.commit_extraction``.
    """

    def __init__(
        self,
        store: JobStore,
        *,
        timeout: float = 30.0,
        limits: ExtractionLimits | None = None,
        worker_command: tuple[str, ...] | list[str] | None = None,
    ) -> None:
        if not isinstance(timeout, (int, float)) or timeout <= 0:
            raise ValueError("timeout must be a positive number")
        self._store = store
        self._timeout = float(timeout)
        self._limits = limits or ExtractionLimits()
        self._worker_command = tuple(worker_command) if worker_command is not None else None
        self._active_work_roots: set[Path] = set()

    def run(
        self,
        job_id: str,
        input_path: Path,
        *,
        key: str,
        actor: str = "worker",
        password: PdfPassword | None = None,
    ) -> ExtractionOutcome:
        view = self._store.get_input(job_id)
        state = self._store.get_job(job_id)
        if state.state not in (JobState.INGESTED, JobState.EXTRACTED):
            raise IllegalTransition("extraction requires an INGESTED or unconfirmed EXTRACTED job")

        lock = JobLock(self._job_lock_path(job_id))
        if not lock.acquire():
            raise IllegalTransition("job lock is held by another supervisor")
        root_path: Path | None = None
        cleanup_done = False
        proc: subprocess.Popen[str] | None = None
        result: ExtractionResult | None = None
        failure: WorkerFailure | None = None
        cleanup_error: WorkerCleanupError | None = None
        try:
            worker_lock = JobLock(self._job_worker_lock_path(job_id))
            if not worker_lock.acquire():
                raise IllegalTransition("job worker is still active")
            worker_lock.release()
            root_path = self._new_worker_root_path(job_id)
            _register_active_root(job_id, root_path)
            self._create_worker_root(root_path, job_id)
            self._active_work_roots.add(root_path)
            password_text = (
                password.reveal().decode("utf-8") + chr(10) if password is not None else None
            )
            try:
                proc = self._spawn(view, input_path, root_path, job_id, password=password)
                try:
                    stdout, _ = proc.communicate(input=password_text, timeout=self._timeout)
                except subprocess.TimeoutExpired:
                    self._kill(proc)
                    with suppress(subprocess.TimeoutExpired):
                        proc.communicate(timeout=5)
                    failure = WorkerFailure("timeout", JobReason.WORKER_INTERRUPTED)
                else:
                    payload = _parse_worker_result(stdout)
                    if proc.returncode != 0:
                        if payload is not None and _error_payload(payload) is not None:
                            failure = _failure_from_error(_error_payload(payload))
                        else:
                            failure = WorkerFailure("worker_crashed", JobReason.WORKER_INTERRUPTED)
                    elif payload is None:
                        failure = WorkerFailure("worker_crashed", JobReason.WORKER_INTERRUPTED)
                    else:
                        result, failure = _result_from_payload(payload, view, self._limits)
            finally:
                if proc is not None:
                    if proc.poll() is None:
                        self._kill(proc)
                    with suppress(subprocess.TimeoutExpired):
                        proc.wait(timeout=5)
                cleanup_error = _cleanup_work_root(root_path, job_id, self._active_work_roots)
                cleanup_done = True
        finally:
            if not cleanup_done and root_path is not None:
                cleanup_error = (
                    _cleanup_work_root(root_path, job_id, self._active_work_roots) or cleanup_error
                )
            lock.release()

        if failure is not None:
            if state.state is not JobState.INGESTED:
                raise IllegalTransition("a failed extraction cannot overwrite an EXTRACTED job")
            pages = tuple(
                PageCommit(page, "UNUSABLE", failure.reason_code, 1.0, 1.0, 0)
                for page in range(1, view.page_count + 1)
            )
            self._store.commit_extraction(
                job_id,
                key=key,
                actor=actor,
                pages=pages,
                reason=failure.job_reason,
            )
            return ExtractionOutcome(
                job_id, None, self._store.get_job(job_id), cleanup_error=cleanup_error
            )

        if result is None:
            raise RuntimeError("supervisor internal error: missing result")
        payload_bytes, payload_sha256 = dump_extraction(result)
        pages = tuple(
            PageCommit(
                page.page_number,
                page.decision,
                page.reason_code,
                page.page_width,
                page.page_height,
                page.rotation,
            )
            for page in result.pages
        )
        if state.state is JobState.EXTRACTED:
            if self._store.extraction_idempotency(job_id, key) is None:
                raise IdempotencyConflict("the key does not match the stored extraction")
            stored = self._store.get_extraction(job_id)
            if stored.payload_sha256 != payload_sha256:
                raise IdempotencyConflict("the same key was used for a different extraction")
            self._store.commit_extraction(
                job_id,
                key=key,
                actor=actor,
                pages=pages,
                payload=PayloadCommit(
                    view.input_sha256,
                    view.page_count,
                    payload_sha256,
                    payload_bytes,
                ),
            )
            return ExtractionOutcome(
                job_id, result, self._store.get_job(job_id), cleanup_error=cleanup_error
            )
        self._store.commit_extraction(
            job_id,
            key=key,
            actor=actor,
            pages=pages,
            payload=PayloadCommit(
                view.input_sha256,
                view.page_count,
                payload_sha256,
                payload_bytes,
            ),
        )
        return ExtractionOutcome(
            job_id, result, self._store.get_job(job_id), cleanup_error=cleanup_error
        )

    def reconcile_scratch(self, job_id: str) -> ScratchReconciliationResult:
        """Remove abandoned worker roots for one job, skipping roots this supervisor has active."""
        return reconcile_job_scratch(
            self._store,
            job_id,
            active_work_roots=self._active_work_roots,
        )

    def _job_lock_path(self, job_id: str) -> Path:
        return self._store.workspace / "jobs" / job_id / "active.lock"

    def _job_worker_lock_path(self, job_id: str) -> Path:
        return self._store.workspace / "jobs" / job_id / "worker.lock"

    def _new_worker_root_path(self, job_id: str) -> Path:
        """Return a unique per-job work-root path without creating it yet."""
        scratch = self._store.workspace / "jobs" / job_id / "scratch"
        scratch.mkdir(mode=0o700, parents=True, exist_ok=True)
        if os.name == "posix":
            os.chmod(scratch, 0o700)
        return scratch / f"t009-worker-{secrets.token_hex(16)}"

    def _create_worker_root(self, work_root: Path, job_id: str) -> None:
        """Create the worker work root and its attempt marker after registration."""
        work_root.mkdir(mode=0o700)
        if os.name == "posix":
            os.chmod(work_root, 0o700)
        marker = work_root / "attempt.json"
        marker.write_text(
            json.dumps(
                {"job_id": job_id, "work_root": str(work_root)},
                separators=(",", ":"),
            ),
            encoding="utf-8",
        )
        if os.name == "posix":
            os.chmod(marker, 0o600)

    def _spawn(
        self,
        view: InputView,
        input_path: Path,
        work_root: Path,
        job_id: str,
        password: PdfPassword | None = None,
    ) -> subprocess.Popen[str]:
        command = (
            list(self._worker_command)
            if self._worker_command is not None
            else [
                sys.executable,
                "-m",
                "core.pdf.worker",
            ]
        )
        command.extend(
            [
                "--input",
                str(input_path),
                "--sha256",
                view.input_sha256,
                "--size",
                str(view.size_bytes),
                "--pages",
                str(view.page_count),
                "--limits-json",
                json.dumps(asdict(self._limits), separators=(",", ":")),
                "--worker-lock",
                str(self._job_worker_lock_path(job_id)),
                "--work-root",
                str(work_root),
                "--worker-deadline",
                str(self._timeout + 0.5),
            ]
        )
        if password is not None:
            command.append("--password-stdin")
        stdin = subprocess.PIPE if password is not None else subprocess.DEVNULL
        if os.name == "nt":
            proc = subprocess.Popen(  # noqa: S603
                command,
                stdin=stdin,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
                creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200),
            )
        else:
            proc = subprocess.Popen(  # noqa: S603
                command,
                stdin=stdin,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
                start_new_session=True,
            )
        # The password is handed to the child through communicate(input=...); it is never
        # written to stdin here or exposed in argv, the environment, a file, or logs.
        return proc

    def _kill(self, proc: subprocess.Popen[str]) -> None:
        if proc.poll() is not None:
            return
        if os.name == "nt":
            subprocess.run(  # noqa: S603,S607
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],  # noqa: S607
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return
        killpg = getattr(os, "killpg", None)
        getpgid = getattr(os, "getpgid", None)
        sigkill = getattr(signal, "SIGKILL", None)
        if callable(killpg) and callable(getpgid) and sigkill is not None:
            with suppress(ProcessLookupError, PermissionError):
                killpg(getpgid(proc.pid), sigkill)
