"""Workspace path guard (R3 #2) and COMMIT failure handling (R3 #4)."""

from __future__ import annotations

import os
import sqlite3
import sys
from pathlib import Path

import pytest

from core.audit import AuditLog
from core.job_store import JobStore, JobStoreError, guard_db_path
from tests.support.job_fixtures import make_store

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="symbolic links and hard links")


def new_workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "workspace"
    ws.mkdir()
    return ws


def open_store(ws: Path, path: Path | str) -> JobStore:
    return JobStore(path, AuditLog(ws / "audit.jsonl"), workspace=ws)


def test_workspace_is_a_required_argument(tmp_path: Path) -> None:
    with pytest.raises(TypeError):
        JobStore(tmp_path / "jobs.db", AuditLog(tmp_path / "a.jsonl"))  # type: ignore[call-arg]


def test_database_inside_the_workspace_is_accepted(tmp_path: Path) -> None:
    ws = new_workspace(tmp_path)
    (ws / "data").mkdir()
    for given in (ws / "jobs.db", Path("jobs.db"), ws / "data" / "jobs.db"):
        with open_store(ws, given) as store:
            assert store.head()
    assert (ws / "jobs.db").exists() and (ws / "data" / "jobs.db").exists()
    assert guard_db_path(ws, "jobs.db") == ws.resolve() / "jobs.db"


def test_paths_outside_the_workspace_are_rejected(tmp_path: Path) -> None:
    ws = new_workspace(tmp_path)
    for bad in (
        tmp_path / "jobs.db",
        tmp_path / "workspace-evil" / "jobs.db",
        Path("/etc/jobs.db"),
    ):
        with pytest.raises(JobStoreError):
            guard_db_path(ws, bad)
        assert not bad.exists()


def test_parent_traversal_is_rejected(tmp_path: Path) -> None:
    ws = new_workspace(tmp_path)
    for bad in ("../jobs.db", "sub/../../jobs.db", str(ws / ".." / "jobs.db")):
        with pytest.raises(JobStoreError):
            guard_db_path(ws, bad)
    assert not (tmp_path / "jobs.db").exists()


def test_workspace_itself_must_exist_and_the_path_must_name_a_file(tmp_path: Path) -> None:
    with pytest.raises(JobStoreError):
        guard_db_path(tmp_path / "missing", "jobs.db")
    ws = new_workspace(tmp_path)
    with pytest.raises(JobStoreError):
        guard_db_path(ws, ws)  # the workspace directory is not a database file
    with pytest.raises(JobStoreError):
        guard_db_path(ws, "nodir/jobs.db")  # never creates directories


def test_a_directory_in_place_of_the_database_is_rejected(tmp_path: Path) -> None:
    ws = new_workspace(tmp_path)
    (ws / "jobs.db").mkdir()
    with pytest.raises(JobStoreError):
        guard_db_path(ws, "jobs.db")


@posix_only
def test_symbolic_link_cases_are_rejected(tmp_path: Path) -> None:
    ws = new_workspace(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()

    (ws / "linkdir").symlink_to(outside, target_is_directory=True)  # parent escapes the workspace
    with pytest.raises(JobStoreError):
        guard_db_path(ws, "linkdir/jobs.db")
    with pytest.raises(JobStoreError):
        guard_db_path(ws, ws / "linkdir" / "jobs.db")

    (outside / "target.db").write_bytes(b"")  # the database file itself is a link
    (ws / "jobs.db").symlink_to(outside / "target.db")
    with pytest.raises(JobStoreError):
        open_store(ws, ws / "jobs.db")

    (ws / "other.db-wal").symlink_to(outside / "wal")  # a sidecar is a link
    with pytest.raises(JobStoreError):
        guard_db_path(ws, "other.db")

    link_ws = tmp_path / "linked-workspace"  # the workspace itself is a link
    link_ws.symlink_to(ws, target_is_directory=True)
    with pytest.raises(JobStoreError):
        guard_db_path(link_ws, "x.db")
    assert not (outside / "wal").exists()
    assert (outside / "target.db").read_bytes() == b""  # nothing was written through the link


@posix_only
def test_a_hard_linked_database_is_rejected(tmp_path: Path) -> None:
    ws = new_workspace(tmp_path)
    (ws / "real.db").write_bytes(b"")
    os.link(ws / "real.db", ws / "jobs.db")
    with pytest.raises(JobStoreError):
        guard_db_path(ws, "jobs.db")


@posix_only
def test_a_workspace_reached_through_a_symlinked_ancestor_is_fine(tmp_path: Path) -> None:
    ws = new_workspace(tmp_path)
    alias = tmp_path / "alias"
    alias.symlink_to(tmp_path, target_is_directory=True)  # only an ANCESTOR is a link
    assert guard_db_path(alias / "workspace", "jobs.db") == ws.resolve() / "jobs.db"


# ---------------------------------------------------------------- COMMIT failure (#4)


class FailingCommit:
    """Delegates to a real connection but fails COMMIT; optionally ROLLBACK too."""

    def __init__(
        self, real: sqlite3.Connection, *, fail_on: int = 1, fail_rollback: bool = False
    ) -> None:
        self._real = real
        self._fail_on = fail_on
        self._commits = 0
        self._fail_rollback = fail_rollback
        self.closed = False

    @property
    def in_transaction(self) -> bool:
        return self._real.in_transaction

    def execute(self, sql: str, *args: object) -> sqlite3.Cursor:
        if sql == "COMMIT":
            self._commits += 1
            if self._commits == self._fail_on:
                raise sqlite3.OperationalError("disk I/O error")
        if sql == "ROLLBACK" and self._fail_rollback:
            raise sqlite3.OperationalError("cannot rollback")
        return self._real.execute(sql, *args)  # type: ignore[arg-type]

    def close(self) -> None:
        self.closed = True
        self._real.close()


@pytest.mark.parametrize("fail_rollback", [False, True])
@pytest.mark.parametrize(
    ("fail_on", "aborted", "confirmed"),
    [
        (1, 0, 0),  # phase 1 (pending row): nothing reached the audit log
        (2, 1, 0),  # phase 2: audit event written, row never committed -> aborted
        (3, 0, 1),  # phase 3: committed, confirmation flag rolled back -> completed
    ],
)
def test_failed_commit_discards_the_connection(
    tmp_path: Path, fail_on: int, aborted: int, confirmed: int, fail_rollback: bool
) -> None:
    store, _ = make_store(tmp_path)
    job = store.create_job(key="k1", actor="owner")
    proxy = FailingCommit(store._conn, fail_on=fail_on, fail_rollback=fail_rollback)
    store._conn = proxy  # type: ignore[assignment]

    with pytest.raises(JobStoreError, match="commit failed"):
        store.create_job(key="k2", actor="owner")
    assert proxy.closed  # the uncertain connection was discarded, not reused
    for use in (
        lambda: store.get_job(job.job_id),
        lambda: store.create_job(key="k3", actor="owner"),
        lambda: store.reconcile(),
        store.head,
    ):
        with pytest.raises(JobStoreError, match="reopen and reconcile"):
            use()
    store.close()  # closing a discarded store is harmless

    # A fresh handle decides from the audit log what happened; nothing is left dangling.
    fresh, fresh_audit = make_store(tmp_path)
    assert fresh.get_job(job.job_id).transitions == 1
    result = fresh.reconcile()
    assert (result.aborted, result.confirmed) == (aborted, confirmed)
    assert fresh.create_job(key="k2", actor="owner").transitions == 1  # replay or fresh create
    assert fresh.reconcile().aborted == 0
    assert fresh_audit.iter_entries().entries


def test_failed_body_rolls_back_and_the_store_stays_usable(tmp_path: Path) -> None:
    store, _ = make_store(tmp_path)
    store.create_job(key="k1", actor="owner")
    with pytest.raises(JobStoreError):
        store.append_anchor("middle")  # raised inside a transaction-free check
    assert store.create_job(key="k2", actor="owner").transitions == 1
    assert not store._conn.in_transaction


@posix_only
def test_path_swapped_while_opening_is_detected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The parent-directory check-then-open race: if the file SQLite opens is not the one the
    guard approved, the store refuses and closes the connection."""
    ws = new_workspace(tmp_path)
    (ws / "data").mkdir()
    real_connect = sqlite3.connect

    def swapping_connect(path: object, *args: object, **kwargs: object) -> sqlite3.Connection:
        target = Path(str(path))
        replacement = target.with_name("replacement.db")
        replacement.write_bytes(b"")
        os.replace(replacement, target)  # a different inode now sits at the approved path
        return real_connect(path, *args, **kwargs)  # type: ignore[call-overload]

    monkeypatch.setattr("core.job_store.sqlite3.connect", swapping_connect)
    with pytest.raises(JobStoreError, match="changed while"):
        open_store(ws, ws / "data" / "jobs.db")
