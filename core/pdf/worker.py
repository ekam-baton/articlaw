"""Isolated PDF extraction worker for the T-009 supervisor.

The worker owns only the parser: it reads one staged PDF, verifies the staged hash/size,
extracts and classifies every page, and writes one JSON line to stdout. It never opens the
JobStore or the audit log. The supervisor owns all state changes and commits atomically.
The process is killed by wall clock; the parser's counters still do not bound parser memory
or CPU, so this is not a sandbox and no memory/network isolation is claimed.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from core.pdf.errors import (
    OutputLimitExceeded,
    PageCountMismatch,
    PdfDependencyUnavailable,
    PdfError,
    PdfExtractionError,
)
from core.pdf.limits import ExtractionLimits, validate_extraction_limits
from core.pdf.locks import JobLock
from core.pdf.models import ExtractionResult
from core.pdf.pipeline import extract_pages

_CHUNK = 1024 * 1024


class WorkerFailure(PdfError):
    """A typed, non-extraction worker failure with a stable page reason code."""

    def __init__(self, reason_code: str) -> None:
        self.reason_code = reason_code
        super().__init__(reason_code)


@contextlib.contextmanager
def _verified_input_copy(
    path: Path,
    expected_sha256: str,
    expected_size: int,
    work_root: Path,
) -> Iterator[Path]:
    """Yield a private verified copy under a job-scoped work root.

    ``work_root`` is the supervisor's per-job directory below the workspace job scratch.
    The copy is written and hashed from one source handle, then parsed from that private
    copy; replacing the original path after verification cannot change what the parser
    reads. The temporary copy directory is removed on normal exit. If the process is
    hard-killed, the supervisor removes ``work_root`` so an uncleaned copy cannot linger
    outside the job workspace.
    """
    work_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == "posix":
        work_root.chmod(0o700)
    with tempfile.TemporaryDirectory(prefix="copy-", dir=work_root) as directory:
        copy = Path(directory) / "input.pdf"
        digest = hashlib.sha256()
        size = 0
        try:
            with path.open("rb") as source, copy.open("xb") as target:
                while chunk := source.read(_CHUNK):
                    target.write(chunk)
                    size += len(chunk)
                    digest.update(chunk)
        except OSError:
            raise WorkerFailure("input_unavailable") from None
        if digest.hexdigest() != expected_sha256 or size != expected_size:
            raise WorkerFailure("input_unavailable")
        if os.name == "posix":
            copy.chmod(0o600)
        yield copy


def run_extraction_worker(
    pdf_path: Path,
    *,
    input_sha256: str,
    input_size: int,
    expected_page_count: int,
    limits: ExtractionLimits,
    work_root: Path,
) -> ExtractionResult:
    """Extract, classify and validate one staged PDF, returning a complete result.

    ``work_root`` must be the supervisor's per-job work directory inside the workspace.
    The worker never falls back to the system temporary directory.
    """
    with _verified_input_copy(pdf_path, input_sha256, input_size, work_root) as verified_path:
        result = extract_pages(
            verified_path,
            input_sha256=input_sha256,
            expected_page_count=expected_page_count,
            input_size=input_size,
            limits=limits,
        )
        validate_extraction_limits(result, input_size, limits)
        return result


def _emit_error(reason: str, error_type: str, **details: object) -> None:
    payload: dict[str, Any] = {"status": "error", "reason": reason, "type": error_type}
    payload.update(details)
    print(json.dumps(payload, separators=(",", ":"), ensure_ascii=False), flush=True)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="core.pdf.worker")
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--size", required=True, type=int)
    parser.add_argument("--pages", required=True, type=int)
    parser.add_argument("--limits-json", required=True)
    parser.add_argument("--worker-lock", type=Path)
    parser.add_argument("--work-root", required=True, type=Path)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    worker_lock: JobLock | None = None
    if args.worker_lock is not None:
        worker_lock = JobLock(args.worker_lock)
        if not worker_lock.acquire():
            _emit_error("configuration_error", "WorkerLockBusy")
            return 1
    try:
        try:
            limits = ExtractionLimits(**json.loads(args.limits_json))
        except (TypeError, ValueError):
            _emit_error("configuration_error", "LimitsJsonError")
            return 1
        try:
            result = run_extraction_worker(
                args.input,
                input_sha256=args.sha256,
                input_size=args.size,
                expected_page_count=args.pages,
                limits=limits,
                work_root=args.work_root,
            )
        except WorkerFailure as exc:
            _emit_error(exc.reason_code, "WorkerFailure")
            return 1
        except OutputLimitExceeded as exc:
            _emit_error(
                "output_limit_exceeded",
                "OutputLimitExceeded",
                limit_name=exc.limit_name,
                actual=exc.actual,
                maximum=exc.maximum,
            )
            return 1
        except PageCountMismatch:
            _emit_error("page_count_mismatch", "PageCountMismatch")
            return 1
        except PdfDependencyUnavailable:
            _emit_error("dependency_unavailable", "PdfDependencyUnavailable")
            return 1
        except PdfExtractionError:
            _emit_error("extraction_failed", "PdfExtractionError")
            return 1
        except Exception:  # noqa: BLE001 - the supervisor sees a typed worker_crashed result
            _emit_error("worker_crashed", "UnexpectedWorkerError")
            return 1
        print(
            json.dumps({"status": "ok", "result": result.to_dict()}, separators=(",", ":")),
            flush=True,
        )
        return 0
    finally:
        if worker_lock is not None:
            worker_lock.release()


if __name__ == "__main__":
    raise SystemExit(main())
