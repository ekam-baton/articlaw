"""Manual T-011 benchmark: OCRia-nano / LiteParse pages per second and peak memory.

Run after the explicit install command has installed liteparse and pulled ocria-nano:

    python tools/benchmark_ocria.py --pdf sample.pdf --output artifacts/benchmarks/ocria.json

The benchmark uses the same adapter and worker/batch path as the app. It never runs at
startup, never imports liteparse for measurement, and never downloads or writes weights.
The output is metrics only: no OCR text and no document contents.

Peak memory is measured for the process that runs the engine. Use --in-process for a
current-process measurement of the engine (closest to the model's own memory); the
default worker mode measures the benchmark parent and marks that the worker child is
separate. On POSIX the ru_maxrss peak is used; on Windows a psapi poller is used when
--in-process is set. This makes the memory number honest about what was measured.
"""

from __future__ import annotations

import argparse
import contextlib
import ctypes
import json
import os
import statistics

try:  # POSIX-only; Windows uses psapi below.
    import resource
except ImportError:  # pragma: no cover - Windows
    resource = None  # type: ignore[assignment]
import sys
import tempfile
import threading
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from pypdf import PdfReader

from core.ocr.adapters.liteparse_ocria import (
    DEFAULT_BATCH_SIZE,
    DEFAULT_BATCH_TIMEOUT_SECONDS,
    LiteParseOcrEngine,
)
from core.ocr.models import OcrOptions, OcrPageRef

TOOL = "T-011 benchmark"


def _sha256_file(path: Path) -> str:
    import hashlib

    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _parse_pages(spec: str | None, page_count: int) -> list[int]:
    if not spec or spec.strip().lower() == "all":
        return list(range(1, page_count + 1))
    pages: set[int] = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            raise ValueError("page range contains an empty item")
        if "-" in part:
            start_text, _, end_text = part.partition("-")
            if not start_text or not end_text:
                raise ValueError(f"invalid page range: {part!r}")
            start, end = int(start_text), int(end_text)
            if start > end:
                raise ValueError(f"page range start is after end: {part!r}")
            pages.update(range(start, end + 1))
        else:
            pages.add(int(part))
    if not pages:
        raise ValueError("no pages selected")
    for page in pages:
        if page < 1 or page > page_count:
            raise ValueError(f"page {page} is outside 1..{page_count}")
    return sorted(pages)


def _page_refs(
    pdf_path: Path,
    page_numbers: Sequence[int],
    *,
    units: str,
    origin: str,
) -> list[OcrPageRef]:
    reader = PdfReader(str(pdf_path))
    page_count = len(reader.pages)
    if any(page < 1 or page > page_count for page in page_numbers):
        raise ValueError(f"page selection is outside 1..{page_count}")
    digest = _sha256_file(pdf_path)
    refs: list[OcrPageRef] = []
    for number in page_numbers:
        box = reader.pages[number - 1].mediabox
        refs.append(
            OcrPageRef(
                input_path=pdf_path,
                input_sha256=digest,
                page_number=number,
                page_count=page_count,
                page_width=float(box.width),
                page_height=float(box.height),
                page_units=units,  # type: ignore[arg-type]
                page_origin=origin,  # type: ignore[arg-type]
            )
        )
    return refs


class _MemoryMonitor:
    """Peak RSS of the current process; POSIX ru_maxrss, Windows psapi poller."""

    def __init__(self) -> None:
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._peak_mb = 0.0

    def start(self) -> None:
        if sys.platform == "win32":
            self._thread = threading.Thread(target=self._poll, daemon=True)
            self._thread.start()
        else:
            self._peak_mb = self._read_peak_mb()

    def stop(self) -> None:
        if self._thread is not None:
            self._stop.set()
            self._thread.join(timeout=2.0)
            self._peak_mb = max(self._peak_mb, self._read_peak_mb())
        else:
            self._peak_mb = max(self._peak_mb, self._read_peak_mb())

    def peak_mb(self) -> float:
        return self._peak_mb

    def _read_peak_mb(self) -> float:
        if sys.platform == "win32":
            return self._windows_working_set_mb()
        if resource is None:  # pragma: no cover - Windows
            return 0.0
        usage = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        if sys.platform == "darwin":
            return usage / (1024 * 1024)
        return usage / 1024

    def _poll(self) -> None:
        while not self._stop.wait(0.05):
            self._peak_mb = max(self._peak_mb, self._windows_working_set_mb())

    def _windows_working_set_mb(self) -> float:
        class _COUNTERS(ctypes.Structure):
            _fields_ = [
                ("cb", ctypes.c_ulong),
                ("PageFaultCount", ctypes.c_ulong),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        counters = _COUNTERS()
        counters.cb = ctypes.sizeof(_COUNTERS)
        psapi = ctypes.windll.psapi  # type: ignore[attr-defined]
        if not psapi.GetProcessMemoryInfo(  # type: ignore[attr-defined]
            ctypes.windll.kernel32.GetCurrentProcess(),  # type: ignore[attr-defined]
            ctypes.byref(counters),
            ctypes.c_ulong(counters.cb),
        ):
            return 0.0
        return counters.WorkingSetSize / (1024 * 1024)


class _WorkerMemoryMonitor:
    """Peak working set of the OCR worker child process (or fallback parent)."""

    def __init__(self) -> None:
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._peak_mb = 0.0
        self._observed = False

    def start(self) -> None:
        if sys.platform == "win32":
            self._thread = threading.Thread(target=self._poll, daemon=True)
            self._thread.start()
        else:
            self._peak_mb = self._child_peak_mb()
            self._observed = self._peak_mb > 0.0

    def stop(self) -> None:
        if self._thread is not None:
            self._stop.set()
            self._thread.join(timeout=2.0)
            self._peak_mb = max(self._peak_mb, self._child_peak_mb())
            self._observed = self._observed or self._peak_mb > 0.0
        else:
            self._peak_mb = max(self._peak_mb, self._child_peak_mb())
            self._observed = self._observed or self._peak_mb > 0.0

    def peak_mb(self) -> float:
        return self._peak_mb

    def observed(self) -> bool:
        return self._observed

    def _poll(self) -> None:
        while not self._stop.wait(0.05):
            self._peak_mb = max(self._peak_mb, self._child_peak_mb())
            self._observed = self._observed or self._peak_mb > 0.0

    def _child_peak_mb(self) -> float:
        if sys.platform == "win32":
            return self._windows_child_peak_mb()
        return self._posix_child_peak_mb()

    def _posix_child_peak_mb(self) -> float:
        peak = 0.0
        proc = Path("/proc")
        try:
            entries = list(proc.iterdir())
        except OSError:
            return 0.0
        for entry in entries:
            if not entry.name.isdigit():
                continue
            try:
                status = (entry / "status").read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            if f"PPid:\t{os.getpid()}" not in status:
                continue
            for line in status.splitlines():
                if line.startswith("VmHWM:"):
                    with contextlib.suppress(IndexError, ValueError):
                        peak = max(peak, int(line.split()[1]) / 1024)
                    break
        return peak

    def _windows_child_peak_mb(self) -> float:
        class _PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", ctypes.c_ulong),
                ("cntUsage", ctypes.c_ulong),
                ("th32ProcessID", ctypes.c_ulong),
                ("th32DefaultHeapID", ctypes.c_ulong),
                ("th32ModuleID", ctypes.c_ulong),
                ("cntThreads", ctypes.c_ulong),
                ("th32ParentProcessID", ctypes.c_ulong),
                ("pcPriClassBase", ctypes.c_long),
                ("dwFlags", ctypes.c_ulong),
                ("szExeFile", ctypes.c_wchar * 260),
            ]

        class _COUNTERS(ctypes.Structure):
            _fields_ = [
                ("cb", ctypes.c_ulong),
                ("PageFaultCount", ctypes.c_ulong),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        psapi = ctypes.windll.psapi  # type: ignore[attr-defined]
        snapshot = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)  # TH32CS_SNAPPROCESS
        if snapshot == -1:
            return 0.0
        try:
            entry = _PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
            if not psapi.Process32FirstW(snapshot, ctypes.byref(entry)):  # type: ignore[attr-defined]
                return 0.0
            peak = 0.0
            while True:
                if entry.th32ParentProcessID == os.getpid():
                    counters = _COUNTERS()
                    counters.cb = ctypes.sizeof(_COUNTERS)
                    if psapi.GetProcessMemoryInfo(  # type: ignore[attr-defined]
                        kernel32.OpenProcess(0x0010 | 0x0400, False, entry.th32ProcessID),
                        ctypes.byref(counters),
                        ctypes.c_ulong(counters.cb),
                    ):
                        peak = max(peak, counters.WorkingSetSize / (1024 * 1024))
                if not psapi.Process32NextW(snapshot, ctypes.byref(entry)):  # type: ignore[attr-defined]
                    break
            return peak
        finally:
            kernel32.CloseHandle(snapshot)  # type: ignore[attr-defined]


def _engine_for(args: argparse.Namespace) -> LiteParseOcrEngine:
    return LiteParseOcrEngine(
        use_worker=not args.in_process,
        batch_size=args.batch_size,
        timeout=args.timeout,
        memory_ceiling_mb=args.memory_ceiling_mb,
    )


def _run(args: argparse.Namespace) -> dict[str, Any]:
    pdf = args.pdf
    reader = PdfReader(str(pdf))
    page_numbers = _parse_pages(args.pages, len(reader.pages))
    pages = _page_refs(
        pdf,
        page_numbers,
        units=args.units,
        origin=args.origin,
    )
    options = OcrOptions(
        dpi=args.dpi,
        languages=tuple(args.language),
        password=None,
    )
    engine = _engine_for(args)
    availability = engine.availability()
    if availability != "INSTALLED":
        raise RuntimeError(
            f"OCRia/LiteParse is not available ({availability}); "
            "run the explicit install command and pull ocria-nano first."
        )

    monitor: _MemoryMonitor | _WorkerMemoryMonitor = (
        _MemoryMonitor() if args.in_process else _WorkerMemoryMonitor()
    )
    timings: list[float] = []
    try:
        monitor.start()
        for _ in range(max(0, args.warmup)):
            engine.parse_batch(
                pages,
                options,
                batch_size=args.batch_size,
                timeout=args.timeout,
                memory_ceiling_mb=args.memory_ceiling_mb,
            )  # warmup
        for _ in range(max(0, args.repeats)):
            started = time.perf_counter()
            result = engine.parse_batch(
                pages,
                options,
                batch_size=args.batch_size,
                timeout=args.timeout,
                memory_ceiling_mb=args.memory_ceiling_mb,
            )
            elapsed = time.perf_counter() - started
            if len(result.pages) != len(pages):
                raise RuntimeError(
                    f"batch returned an unexpected page count: {len(result.pages)} != {len(pages)}"
                )
            timings.append(elapsed)
    finally:
        monitor.stop()

    total_seconds = sum(timings)
    pages_per_second = len(pages) * len(timings) / total_seconds if total_seconds else 0.0
    per_repeat = [len(pages) / elapsed if elapsed > 0 else 0.0 for elapsed in timings]
    return {
        "tool": TOOL,
        "ok": True,
        "engine": "liteparse-ocria",
        "engine_version": engine.engine_version,
        "pdf": str(pdf),
        "page_count": len(reader.pages),
        "pages": page_numbers,
        "page_count_selected": len(pages),
        "batch_size": args.batch_size,
        "timeout_seconds": args.timeout,
        "memory_ceiling_mb": args.memory_ceiling_mb,
        "in_process": args.in_process,
        "repeats": len(timings),
        "warmup": max(0, args.warmup),
        "pages_per_second": pages_per_second,
        "median_pages_per_second": statistics.median(per_repeat) if per_repeat else 0.0,
        "total_seconds": total_seconds,
        "per_repeat_seconds": timings,
        "peak_memory_mb": monitor.peak_mb(),
        "memory_scope": (
            "in-process engine/OCR process (current process)"
            if args.in_process
            else (
                "OCR worker child process (peak working set)"
                if getattr(monitor, "observed", lambda: False)()
                else "benchmark parent process; worker child not observed"
            )
        ),
        "measurement_method": (
            "ru_maxrss (POSIX) / psapi working-set poll (Windows)"
            if args.in_process
            else "POSIX /proc/VmHWM or Windows Toolhelp/GetProcessMemoryInfo worker-child peak"
        ),
    }


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=path.name + ".",
        suffix=".tmp",
        dir=str(path.parent),
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, sort_keys=True)
            handle.write("\n")
        Path(tmp_name).replace(path)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Benchmark OCRia-nano / LiteParse pages per second and peak memory.",
    )
    parser.add_argument("--pdf", type=Path, required=True, help="synthetic or real PDF to scan")
    parser.add_argument(
        "--pages", default="all", help="page range/list, e.g. 1-5 or 1,3,5 (default: all)"
    )
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    parser.add_argument("--timeout", type=float, default=DEFAULT_BATCH_TIMEOUT_SECONDS)
    parser.add_argument("--memory-ceiling-mb", type=int, default=None)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--warmup", type=int, default=1, help="discarded warmup runs (default: 1)")
    parser.add_argument(
        "--in-process", action="store_true", help="run the engine in-process for memory measurement"
    )
    parser.add_argument("--units", choices=("points", "pixels"), default="points")
    parser.add_argument("--origin", choices=("pdf", "image"), default="pdf")
    parser.add_argument("--dpi", type=int, default=200)
    parser.add_argument("--language", action="append", default=[], dest="language")
    parser.add_argument("--output", type=Path, default=None, help="write the metrics JSON here")
    args = parser.parse_args(argv)

    if args.repeats < 0:
        parser.error("--repeats must be >= 0")
    if args.warmup < 0:
        parser.error("--warmup must be >= 0")
    if args.batch_size <= 0:
        parser.error("--batch-size must be positive")
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    if args.memory_ceiling_mb is not None and args.memory_ceiling_mb <= 0:
        parser.error("--memory-ceiling-mb must be positive")
    if not args.pdf.is_file():
        print(f"PDF not found: {args.pdf}", file=sys.stderr)
        return 2

    try:
        payload = _run(args)
    except Exception as exc:
        reason = getattr(exc, "reason_code", None) or type(exc).__name__
        detail = getattr(exc, "detail", None) or str(exc)
        print(f"benchmark failed: {reason}: {detail}", file=sys.stderr)
        if args.output is not None and args.output.exists():
            args.output.unlink()
        return 1

    if args.output is not None:
        _write_json(args.output, payload)
        print(f"wrote {args.output}")
    print(
        f"{payload['pages_per_second']:.2f} pages/s over "
        f"{payload['repeats']} repeats ({payload['page_count_selected']} pages); "
        f"peak memory {payload['peak_memory_mb']:.1f} MB "
        f"({payload['memory_scope']})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
