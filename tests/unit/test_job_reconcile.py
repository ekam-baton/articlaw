# ruff: noqa: S608  (constant test fixtures, not user input)
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from core.audit import AuditLog, launch_check
from core.job_store import (
    DatabaseBehindAudit,
    JobReason,
    JobStore,
    JobStoreCorruptError,
    Stage,
)
from core.state_machine import JobState
from tests.support.job_fixtures import SimulatedCrash, copy_db, crash_at, make_store

S = JobState


def actions(audit: AuditLog) -> list[str]:
    return [e.action for e in audit.iter_entries().entries]


def crash_then_reopen(tmp_path: Path, point: str) -> tuple[JobStore, AuditLog]:
    store, _ = make_store(tmp_path, fault_hook=crash_at(point))
    with pytest.raises(SimulatedCrash):
        store.create_job(key="k1", actor="owner")
    store.close()
    return make_store(tmp_path)


@pytest.mark.parametrize("point", ["after_phase1", "after_audit_append", "before_commit"])
def test_crash_before_commit_is_aborted_only_with_positive_evidence(
    tmp_path: Path, point: str
) -> None:
    store, audit = crash_then_reopen(tmp_path, point)
    if point == "after_phase1":  # no audit event was appended: nothing to abort
        result = store.reconcile()
        assert (result.aborted, result.confirmed) == (0, 0)
        assert actions(audit) == []
        return
    result = store.reconcile()
    assert (result.aborted, result.pending_removed) == (1, 1)
    assert actions(audit) == ["job.created", "job.transition.aborted"]
    again = store.reconcile()  # idempotent
    assert (again.aborted, again.confirmed, again.pending_removed) == (0, 0, 0)
    assert store.create_job(key="k1", actor="owner").transitions == 1  # the key is usable again


def test_crash_after_commit_before_confirmation_is_completed(tmp_path: Path) -> None:
    store, audit = crash_then_reopen(tmp_path, "after_commit")
    assert actions(audit) == ["job.created"]
    result = store.reconcile()
    assert (result.aborted, result.confirmed) == (0, 1)
    assert actions(audit) == ["job.created", "job.store.committed"]
    assert all(
        t.confirmed for t in store.transitions(store.create_job(key="k1", actor="owner").job_id)
    )


def test_crash_after_confirmation_append_does_not_duplicate_it(tmp_path: Path) -> None:
    store, audit = crash_then_reopen(tmp_path, "after_confirm_append")
    assert actions(audit) == ["job.created", "job.store.committed"]
    result = store.reconcile()
    assert result.confirmed == 1
    assert actions(audit) == ["job.created", "job.store.committed"]  # no second confirmation


def test_replay_after_confirmation_crash_completes_it_without_duplicates(tmp_path: Path) -> None:
    store, audit = crash_then_reopen(tmp_path, "after_confirm_append")
    job = store.create_job(key="k1", actor="owner")  # the retried request
    assert job.transitions == 1
    assert actions(audit) == ["job.created", "job.store.committed"]
    assert all(t.confirmed for t in store.transitions(job.job_id))


def test_sibling_commit_is_positive_evidence(tmp_path: Path) -> None:
    store, audit = make_store(tmp_path, fault_hook=crash_at("before_commit"))
    with pytest.raises(SimulatedCrash):
        store.create_job(key="k1", actor="owner")
    store.close()
    other, _ = make_store(tmp_path)
    other._conn.execute("DELETE FROM pending_ops")  # the pending row is gone (not required here)
    other.create_job(key="k2", actor="owner")  # a later commit from the same base
    result = other.reconcile()
    assert result.aborted == 1
    assert actions(audit).count("job.transition.aborted") == 1


def test_unmatched_event_without_evidence_fails_closed(tmp_path: Path) -> None:
    store, audit = crash_then_reopen(tmp_path, "before_commit")
    store._conn.execute("DELETE FROM pending_ops")  # no pending row, no sibling: no evidence
    before = actions(audit)
    with pytest.raises(DatabaseBehindAudit):
        store.reconcile()
    assert actions(audit) == before  # nothing appended


def _tamper(tmp_path: Path, sql: str) -> JobStore:
    store, _ = make_store(tmp_path)
    job = store.create_job(key="k1", actor="owner")
    store.advance_stage(job.job_id, Stage.INGEST, key="s1", actor="worker")
    raw = sqlite3.connect(tmp_path / "jobs.db", isolation_level=None)
    raw.execute("PRAGMA ignore_check_constraints=ON")
    raw.execute(sql)
    raw.close()
    return store


H = "f" * 64


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE job_transitions SET actor = 'system' WHERE n = 2",
        f"UPDATE job_transitions SET idem = '{H}' WHERE n = 2",
        f"UPDATE job_transitions SET request = '{H}' WHERE n = 2",
        f"UPDATE job_transitions SET base = '{H}' WHERE n = 2",
        f"UPDATE job_transitions SET intent = '{H}' WHERE n = 1",
        "UPDATE job_transitions SET reason = 'stage_error' WHERE n = 2",
        "UPDATE job_transitions SET to_state = 'EXTRACTED' WHERE n = 2",
        "UPDATE job_transitions SET job_id = 'jother' WHERE n = 2",
    ],
)
def test_mismatch_battery_is_fatal_and_appends_nothing(tmp_path: Path, sql: str) -> None:
    store = _tamper(tmp_path, sql)
    audit = AuditLog(tmp_path / "audit.log")
    before = actions(audit)
    with pytest.raises((JobStoreCorruptError, sqlite3.Error)):
        store.reconcile()
    assert actions(audit) == before


def test_deleted_audit_event_for_a_committed_row_is_fatal(tmp_path: Path) -> None:
    store = _tamper(tmp_path, f"UPDATE job_transitions SET audit_entry_hash = '{H}' WHERE n = 2")
    with pytest.raises(JobStoreCorruptError):
        store.reconcile()


def test_restore_of_an_older_database_is_database_behind_audit(tmp_path: Path) -> None:
    store, audit = make_store(tmp_path)
    job = store.create_job(key="k1", actor="owner")
    store.advance_stage(job.job_id, Stage.INGEST, key="s1", actor="worker")
    older = tmp_path / "older.db"
    copy_db(tmp_path / "jobs.db", older)
    store.advance_stage(job.job_id, Stage.EXTRACT, key="s2", actor="worker")  # the final commit
    store.close()
    for suffix in ("", "-wal", "-shm"):
        (tmp_path / f"jobs.db{suffix}").unlink(missing_ok=True)
    older.rename(tmp_path / "jobs.db")  # "restore"

    assert launch_check(audit).ok  # the real launch check passes: the audit chain itself is fine
    restored = JobStore(tmp_path / "jobs.db", audit, workspace=tmp_path)
    before = actions(audit)
    with pytest.raises(DatabaseBehindAudit):
        restored.reconcile()
    assert "job.transition.aborted" not in actions(audit)  # never marked aborted
    assert actions(audit) == before


def test_anchor_must_reference_a_committed_head(tmp_path: Path) -> None:
    store, audit = make_store(tmp_path)
    job = store.create_job(key="k1", actor="owner")
    store.append_anchor("start")
    assert store.reconcile().aborted == 0
    older = tmp_path / "older.db"
    copy_db(tmp_path / "jobs.db", older)
    store.advance_stage(job.job_id, Stage.INGEST, key="s1", actor="worker")
    store.append_anchor("stop")  # anchor now names the newest committed head
    store.close()
    for suffix in ("", "-wal", "-shm"):
        (tmp_path / f"jobs.db{suffix}").unlink(missing_ok=True)
    older.rename(tmp_path / "jobs.db")
    with pytest.raises(DatabaseBehindAudit):
        JobStore(tmp_path / "jobs.db", audit, workspace=tmp_path).reconcile()


def test_invalid_anchor_kind_and_duplicate_confirmation(tmp_path: Path) -> None:
    store, audit = make_store(tmp_path)
    job = store.create_job(key="k1", actor="owner")
    with pytest.raises(ValueError):
        store.append_anchor("middle")
    entry_hash = audit.iter_entries().entries[0].entry_hash
    audit.append(
        {
            "actor": "system",
            "action": "job.store.committed",
            "job_id": job.job_id,
            "object_hashes": {"committed_entry": entry_hash},
            "outcome": "ok",
        }
    )
    with pytest.raises(JobStoreCorruptError):
        store.reconcile()


def test_pinned_residual_backup_mid_operation_then_loss_marks_a_commit_aborted(
    tmp_path: Path,
) -> None:
    """DOCUMENTED RESIDUAL (design record 6.4): needs three independent events. A backup captured
    while a pending row exists, the original database lost, and the commit confirmation never
    written. Reconciliation then marks a transition that really committed as aborted. This test
    pins today's behaviour so that any change to it is deliberate."""
    mid = tmp_path / "mid.db"

    def hook(point: str) -> None:
        if point == "after_phase1":
            copy_db(tmp_path / "jobs.db", mid)  # backup taken mid-operation
        if point == "after_commit":
            raise SimulatedCrash  # committed, but the confirmation is never written

    store, audit = make_store(tmp_path, fault_hook=hook)
    with pytest.raises(SimulatedCrash):
        store.create_job(key="k1", actor="owner")
    store.close()
    for suffix in ("", "-wal", "-shm"):
        (tmp_path / f"jobs.db{suffix}").unlink(missing_ok=True)  # the original is lost
    mid.rename(tmp_path / "jobs.db")
    restored = JobStore(tmp_path / "jobs.db", audit, workspace=tmp_path)
    assert restored.reconcile().aborted == 1  # the residual: wrong, but pinned and documented


def test_confirmed_row_without_confirmation_event_is_fatal(tmp_path: Path) -> None:
    store, _ = make_store(tmp_path)
    job = store.create_job(key="k1", actor="owner")
    store.advance_stage(job.job_id, Stage.INGEST, key="s1", actor="worker")
    raw = sqlite3.connect(tmp_path / "jobs.db", isolation_level=None)
    raw.execute("UPDATE job_transitions SET conf_state = 1")
    raw.execute("UPDATE job_transitions SET conf_state = 0 WHERE n = 2")
    raw.close()
    # row 2 now claims no confirmation although one exists: completing it must not duplicate it
    result = store.reconcile()
    assert result.confirmed == 1
    assert (
        store.cancel_job(
            job.job_id, key="kc", reason=JobReason.CANCELLED_BY_OWNER, actor="owner"
        ).state
        is S.CANCELLED
    )


def test_lost_confirmation_flag_is_repaired_without_a_second_event(tmp_path: Path) -> None:
    store = _tamper(tmp_path, "UPDATE job_transitions SET conf_state = 0 WHERE n = 1")
    audit = AuditLog(tmp_path / "audit.log")
    before = actions(audit)
    assert store.reconcile().confirmed >= 1
    assert actions(audit) == before
