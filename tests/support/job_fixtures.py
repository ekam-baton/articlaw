"""Shared fixtures for T-006A tests: a fake clock, a simulated crash, store construction."""

from __future__ import annotations

import shutil
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from core.audit import AuditLog
from core.job_store import JobStore


class SimulatedCrash(BaseException):  # noqa: N818  (BaseException so no `except Exception` hides it)
    """Raised by a fault hook to model a process dying at a named point."""


class FakeClock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 19, 9, 0, 0, tzinfo=UTC)
        self.calls = 0

    def __call__(self) -> datetime:
        self.calls += 1
        self.now += timedelta(seconds=1)
        return self.now


def crash_at(point: str) -> Callable[[str], None]:
    def hook(name: str) -> None:
        if name == point:
            raise SimulatedCrash

    return hook


def make_store(
    directory: Path,
    *,
    fault_hook: Callable[[str], None] | None = None,
    clock: Callable[[], datetime] | None = None,
) -> tuple[JobStore, AuditLog]:
    audit = AuditLog(directory / "audit.log", clock=clock)
    store = JobStore(
        directory / "jobs.db", audit, workspace=directory, clock=clock, fault_hook=fault_hook
    )
    return store, audit


def copy_db(source: Path, destination: Path) -> None:
    """Consistent copy through SQLite's backup API (what a careful backup would do)."""
    src = sqlite3.connect(source)
    dst = sqlite3.connect(destination)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


def raw_copy(source: Path, destination: Path) -> None:
    shutil.copyfile(source, destination)
