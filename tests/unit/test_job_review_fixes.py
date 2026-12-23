"""Independent review of PR #23: write-time integrity, init cleanup, migrations, busy phase 3."""

from __future__ import annotations

import inspect
import sqlite3
from pathlib import Path

import pytest

import core.job_store as job_store_module
from core.audit import AuditLog
from core.job_store import (
    ConfirmationPending,
    JobStore,
    JobStoreCorruptError,
    JobStoreError,
)
from core.migrations import Migration
from tests.support.job_fixtures import make_store


def _db_counts(path: Path) -> tuple[int, int, int]:
    conn = sqlite3.connect(path)
    try:
        return tuple(  # type: ignore[return-value]
            conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]  # noqa: S608
            for t in ("jobs", "job_transitions", "pending_ops")
        )
    finally:
        conn.close()


def _reopen(tmp_path: Path) -> JobStore:
    return JobStore(tmp_path / "jobs.db", AuditLog(tmp_path / "audit.log"), workspace=tmp_path)


def _damage_deleted(tmp_path: Path) -> None:
    (tmp_path / "audit.log").unlink()


def _damage_replaced(tmp_path: Path) -> None:
    other = tmp_path / "other"
    other.mkdir()
    foreign = AuditLog(other / "audit.log")
    foreign.append({"actor": "system", "action": "x.y", "job_id": None, "outcome": "ok"})
    (tmp_path / "audit.log").write_bytes((other / "audit.log").read_bytes())


@pytest.mark.parametrize("damage", [_damage_deleted, _damage_replaced])
@pytest.mark.parametrize("operation", ["create", "anchor", "advance"])
def test_writes_fail_closed_when_the_database_disagrees_with_the_audit_log(
    tmp_path: Path, damage: object, operation: str
) -> None:
    store, _ = make_store(tmp_path)
    job = store.create_job(key="k1", actor="owner")
    store.close()
    damage(tmp_path)  # type: ignore[operator]
    audit_path = tmp_path / "audit.log"
    audit_before = audit_path.read_bytes() if audit_path.exists() else None
    counts_before = _db_counts(tmp_path / "jobs.db")

    fresh = _reopen(tmp_path)
    with pytest.raises(JobStoreCorruptError):
        if operation == "create":
            fresh.create_job(key="k2", actor="owner")
        elif operation == "anchor":
            fresh.append_anchor("start")
        else:
            fresh.advance_stage(job.job_id, job_store_module.Stage.INGEST, key="k3", actor="worker")
    fresh.close()

    # Nothing was appended to the audit log (a deleted log is not silently recreated) ...
    after = audit_path.read_bytes() if audit_path.exists() else None
    assert after == audit_before
    # ... and the database gained no job, transition or leftover pending row.
    assert _db_counts(tmp_path / "jobs.db") == counts_before


def test_healthy_store_still_creates_and_anchors(tmp_path: Path) -> None:
    store, _ = make_store(tmp_path)
    store.append_anchor("start")
    a = store.create_job(key="k1", actor="owner")
    b = store.create_job(key="k2", actor="owner")
    store.append_anchor("stop")
    assert a.job_id != b.job_id


def test_failed_migration_closes_the_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[sqlite3.Connection] = []
    real_connect = sqlite3.connect

    def recording_connect(*args: object, **kwargs: object) -> sqlite3.Connection:
        conn = real_connect(*args, **kwargs)  # type: ignore[call-overload]
        opened.append(conn)
        return conn  # type: ignore[no-any-return]

    bad = (Migration(version=1, name="bad", statements=("THIS IS NOT SQL",)),)
    monkeypatch.setattr("core.job_store.sqlite3.connect", recording_connect)
    monkeypatch.setattr("core.job_store.MIGRATIONS", bad)
    with pytest.raises(sqlite3.Error):
        _reopen(tmp_path)
    assert len(opened) == 1
    with pytest.raises(sqlite3.ProgrammingError):  # a closed connection
        opened[0].execute("SELECT 1")


def test_there_is_no_public_migrations_parameter() -> None:
    assert "migrations" not in inspect.signature(JobStore.__init__).parameters
    with pytest.raises(TypeError):
        JobStore(  # type: ignore[call-arg]
            "jobs.db", AuditLog(Path("a.log")), workspace=Path("."), migrations=()
        )


def test_busy_database_in_phase_three_reports_pending_and_the_same_key_completes_it(
    tmp_path: Path,
) -> None:
    blocker = sqlite3.connect(tmp_path / "jobs.db", isolation_level=None)

    def block_after_commit(point: str) -> None:
        if point == "after_commit":  # phase 2 committed; phase 3 has not started
            blocker.execute("BEGIN IMMEDIATE")

    store, audit = make_store(tmp_path, fault_hook=block_after_commit)
    store._conn.execute("PRAGMA busy_timeout=50")  # keep the test fast

    with pytest.raises(ConfirmationPending, match="retry with the same key"):
        store.create_job(key="k1", actor="owner")
    assert isinstance(ConfirmationPending("x"), JobStoreError)
    assert not store._conn.in_transaction  # the handle is still usable, not discarded
    blocker.execute("ROLLBACK")

    # The transition committed exactly once but is not yet confirmed.
    committed = [e for e in audit.iter_entries().entries if e.action == "job.store.committed"]
    assert committed == []
    store._fault_hook = None
    replay = store.create_job(key="k1", actor="owner")  # same key: replayed, not repeated
    assert replay.transitions == 1
    entries = audit.iter_entries().entries
    assert sum(e.action == "job.store.committed" for e in entries) == 1
    assert sum(e.action.startswith("job.") and "store" not in e.action for e in entries) == 1
    assert store.transitions(replay.job_id)[0].confirmed
    assert store.reconcile().aborted == 0
    blocker.close()
    store.close()


@pytest.mark.parametrize("operation", ["create", "anchor", "advance"])
@pytest.mark.parametrize("scope", ["all_jobs", "latest_transition_only"])
def test_writes_fail_closed_when_confirmed_audit_commits_are_missing_from_the_database(
    tmp_path: Path, operation: str, scope: str
) -> None:
    store, _ = make_store(tmp_path)
    first = store.create_job(key="k1", actor="owner")
    second = store.create_job(key="k2", actor="owner")
    store.advance_stage(second.job_id, job_store_module.Stage.INGEST, key="k3", actor="worker")
    store.close()

    # Delete rows through a separate connection with foreign keys OFF; the audit log is untouched.
    raw = sqlite3.connect(tmp_path / "jobs.db", isolation_level=None)
    raw.execute("PRAGMA foreign_keys=OFF")
    if scope == "all_jobs":
        for table in ("checkpoints", "job_transitions", "jobs"):
            raw.execute(f"DELETE FROM {table}")  # noqa: S608
    else:  # a whole job removed, and the newest transition of the other removed
        raw.execute(
            "DELETE FROM checkpoints WHERE job_id = ? AND transition_n = 2", (second.job_id,)
        )
        raw.execute("DELETE FROM job_transitions WHERE job_id = ? AND n = 2", (second.job_id,))
        raw.execute(
            "UPDATE jobs SET state = 'CREATED', n = 1, last_idem ="
            " (SELECT idem FROM job_transitions WHERE job_id = ? AND n = 1) WHERE job_id = ?",
            (second.job_id, second.job_id),
        )
    raw.close()
    audit_before = (tmp_path / "audit.log").read_bytes()
    counts_before = _db_counts(tmp_path / "jobs.db")

    fresh = _reopen(tmp_path)
    with pytest.raises(JobStoreCorruptError):
        if operation == "create":
            fresh.create_job(key="k9", actor="owner")
        elif operation == "anchor":
            fresh.append_anchor("start")
        else:
            fresh.advance_stage(
                first.job_id, job_store_module.Stage.INGEST, key="k8", actor="worker"
            )
    fresh.close()

    assert (tmp_path / "audit.log").read_bytes() == audit_before  # no new audit event
    assert _db_counts(tmp_path / "jobs.db") == counts_before  # no job, transition or pending row
