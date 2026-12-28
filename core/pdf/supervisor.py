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


_LEASE_TTL = 30.0
_LEASE_HEARTBEAT = 10.0


def _read_lease(path: Path) -> dict[str, object] | None:
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    expires_at = data.get("expires_at")
    if not isinstance(expires_at, (int, float)):
        return None
    if float(expires_at) <= time.time():
        return None
    return data


def _write_lease(path: Path, token: str, expires_at: float) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(
        {"token": token, "pid": os.getpid(), "expires_at": expires_at},
        separators=(",", ":"),
    )
    temp = path.with_name(f"{path.name}.{token}.tmp")
    temp.write_text(payload, encoding="utf-8")
    os.replace(temp, path)


def _acquire_job_lease(path: Path, ttl: float = _LEASE_TTL) -> str | None:
    for _ in range(20):
        if _read_lease(path) is not None:
            return None
        token = secrets.token_hex(16)
        try:
            _write_lease(path, token, time.time() + ttl)
        except OSError:
            continue
        current = _read_lease(path)
        if current is not None and current.get("token") == token:
            return token
        return None
    return None


def _release_job_lease(path: Path, token: str) -> None:
    current = _read_lease(path)
    if current is None or current.get("token") != token:
        return
    with suppress(OSError):
        path.unlink()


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


class _JobLeaseHandle:
    """Lease held for the duration of a worker run, renewed by a heartbeat."""

    def __init__(self, path: Path, ttl: float = _LEASE_TTL) -> None:
        self._path = path
        self._ttl = ttl
        self._token: str | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def acquire(self) -> bool:
        token = _acquire_job_lease(self._path, self._ttl)
        if token is None:
            return False
        self._token = token
        self._thread = threading.Thread(target=self._heartbeat, daemon=True)
        self._thread.start()
        return True

    def _heartbeat(self) -> None:
        while not self._stop.wait(_LEASE_HEARTBEAT):
            token = self._token
            if token is None:
                return
            try:
                _write_lease(self._path, token, time.time() + self._ttl)
            except OSError:
                return

    def release(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=_LEASE_HEARTBEAT * 2)
        token = self._token
        self._token = None
        if token is not None:
            _release_job_lease(self._path, token)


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


def reconcile_job_scratch(
    store: JobStore,
    job_id: str,
    *,
    active_work_roots: Iterable[Path],
) -> ScratchReconciliationResult:
    """Remove abandoned worker work roots for one job, skipping active roots.

    The job ID is validated with JobStore's rules, the resolved scratch path must stay
    under the workspace jobs directory, and roots in ``active_work_roots`` are skipped
    rather than deleted.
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
    lease_path = job_dir / "active.lock"
    token = _acquire_job_lease(lease_path)
    if token is None:
        # Another supervisor holds the job lease for a live run; delete nothing.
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
    try:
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
        _release_job_lease(lease_path, token)


def _failure_from_error(error: object) -> WorkerFailure:
    if not isinstance(error, dict):
        return WorkerFailure("worker_crashed", JobReason.WORKER_INTERRUPTED)
    reason = error.get("reason")
    if not isinstance(reason, str) or not reason:
        return WorkerFailure("worker_crashed", JobReason.WORKER_INTERRUPTED)
    if reason in {"timeout", "worker_crashed"}:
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
    with the staged input path, hash, size, page count and limits; it writes one JSON result
    line. The supervisor validates the result, maps any worker failure to a complete
    all-UNUSABLE page set, and calls ``JobStore.commit_extraction``.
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
    ) -> ExtractionOutcome:
        view = self._store.get_input(job_id)
        state = self._store.get_job(job_id)
        if state.state not in (JobState.INGESTED, JobState.EXTRACTED):
            raise IllegalTransition("extraction requires an INGESTED or unconfirmed EXTRACTED job")

        lease = _JobLeaseHandle(self._job_lock_path(job_id))
        if not lease.acquire():
            raise IllegalTransition("job lease is held by another supervisor")
        root_path: Path | None = None
        cleanup_done = False
        proc: subprocess.Popen[str] | None = None
        result: ExtractionResult | None = None
        failure: WorkerFailure | None = None
        cleanup_error: WorkerCleanupError | None = None
        try:
            root_path = self._new_worker_root_path(job_id)
            _register_active_root(job_id, root_path)
            self._create_worker_root(root_path)
            self._active_work_roots.add(root_path)
            try:
                proc = self._spawn(view, input_path, root_path)
                try:
                    stdout, _ = proc.communicate(timeout=self._timeout)
                except subprocess.TimeoutExpired:
                    self._kill(proc)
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
            lease.release()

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

    def _new_worker_root_path(self, job_id: str) -> Path:
        """Return a unique per-job work-root path without creating it yet."""
        scratch = self._store.workspace / "jobs" / job_id / "scratch"
        scratch.mkdir(mode=0o700, parents=True, exist_ok=True)
        if os.name == "posix":
            os.chmod(scratch, 0o700)
        return scratch / f"t009-worker-{secrets.token_hex(16)}"

    def _create_worker_root(self, work_root: Path) -> None:
        """Create the worker work root after it is registered as active."""
        work_root.mkdir(mode=0o700)
        if os.name == "posix":
            os.chmod(work_root, 0o700)

    def _spawn(
        self,
        view: InputView,
        input_path: Path,
        work_root: Path,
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
                "--work-root",
                str(work_root),
            ]
        )
        if os.name == "nt":
            return subprocess.Popen(  # noqa: S603
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
                creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200),
            )
        return subprocess.Popen(  # noqa: S603
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            start_new_session=True,
        )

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
