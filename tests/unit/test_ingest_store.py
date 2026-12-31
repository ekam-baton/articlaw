"""T-008: the job_store delta (crash points, replay, tampering, migration)."""

from __future__ import annotations

import hashlib
import io
import sqlite3
from pathlib import Path

import pytest

from core.ingest.service import ingest_pdf
from core.job_store import (
    ConfirmationPending,
    IdempotencyConflict,
    InputNotFound,
    InputRecord,
    InvalidJobRequest,
    JobStore,
    JobStoreCorruptError,
    JobStoreError,
    Stage,
)
from core.migrations import MIGRATIONS, apply_migrations
from core.state_machine import IllegalTransition, JobState
from tests.support import ingest_fixtures as fx
from tests.support.job_fixtures import SimulatedCrash, crash_at, make_store

CONTENT = b"synthetic!"
RECORD = InputRecord(hashlib.sha256(CONTENT).hexdigest(), len(CONTENT), 2, "none")


def stage(root: Path, job_id: str) -> None:
    folder = root / "jobs" / job_id / "input"
    folder.mkdir(parents=True)
    (folder / f"{RECORD.input_sha256}.pdf").write_bytes(CONTENT)


def events(audit, action: str) -> list:
    return [e for e in audit.iter_entries().entries if e.action == action]


def input_rows(root: Path) -> int:
    conn = sqlite3.connect(root / "jobs.db")
    try:
        return conn.execute("SELECT count(*) FROM job_inputs").fetchone()[0]
    finally:
        conn.close()


@pytest.mark.parametrize(
    "point",
    [
        "after_phase1",
        "after_audit_append",
        "before_commit",
        "after_commit",
        "after_confirm_append",
    ],
)
def test_crash_points_leave_both_or_neither_and_retry_converges(tmp_path: Path, point: str) -> None:
    fired = {"armed": False}

    def hook(name: str) -> None:
        if fired["armed"]:
            crash_at(point)(name)

    store, audit, config = fx.workspace(tmp_path, fault_hook=hook)
    job, data = fx.new_job(store), fx.pdf()
    fired["armed"] = True
    with pytest.raises(SimulatedCrash):
        ingest_pdf(store, job, io.BytesIO(data), config=config)
    store.close()

    store, audit = make_store(tmp_path)
    committed = point in ("after_commit", "after_confirm_append")
    assert input_rows(tmp_path) == int(committed)
    state = store.get_job(job).state
    assert state is (JobState.INGESTED if committed else JobState.CREATED)
    view = ingest_pdf(store, job, io.BytesIO(data), config=config)
    store.reconcile()
    assert store.get_input(job) == view and input_rows(tmp_path) == 1
    assert store.get_job(job).transitions == 2
    live = [e for e in events(audit, "job.transition.ingested")]
    aborted = events(audit, "job.transition.aborted")
    assert len(live) - len(aborted) == 1


def test_replay_and_conflicts(tmp_path: Path) -> None:
    store, audit, _ = fx.workspace(tmp_path)
    job = fx.new_job(store)
    first = store.ingest_job(job, RECORD, key="k", actor="worker")
    count = len(audit.iter_entries().entries)
    assert store.ingest_job(job, RECORD, key="k", actor="worker") == first
    assert len(audit.iter_entries().entries) == count
    for other in (InputRecord("b" * 64, 10, 2, "none"), InputRecord("a" * 64, 11, 2, "none")):
        with pytest.raises(IdempotencyConflict):
            store.ingest_job(job, other, key="k", actor="worker")
    with pytest.raises(IllegalTransition):
        store.ingest_job(job, RECORD, key="other", actor="worker")


def test_key_used_by_the_dummy_stage_cannot_claim_an_input(tmp_path: Path) -> None:
    store, _, _ = fx.workspace(tmp_path)
    job = fx.new_job(store)
    store.advance_stage(job, Stage.INGEST, key="k", actor="worker")
    with pytest.raises(IdempotencyConflict):
        store.ingest_job(job, RECORD, key="k", actor="worker")
    with pytest.raises(InputNotFound):
        store.get_input(job)


def test_retry_into_ingested_cannot_add_a_second_input(tmp_path: Path) -> None:
    store, _, _ = fx.workspace(tmp_path)
    job = fx.new_job(store)
    stage(tmp_path, job)
    store.ingest_job(job, RECORD, key="k", actor="worker")
    store.advance_stage(job, Stage.EXTRACT, key="x", actor="worker")
    with pytest.raises(IllegalTransition):
        store.ingest_job(job, RECORD, key="again", actor="worker")
    assert store.get_input(job).input_sha256 == RECORD.input_sha256


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE job_inputs SET size_bytes = 11",
        "UPDATE job_inputs SET page_count = 3",
        "UPDATE job_inputs SET input_sha256 = '" + "b" * 64 + "'",
        "UPDATE job_inputs SET commitment = '" + "c" * 64 + "'",
        "UPDATE job_inputs SET encrypted = 1",
        "DELETE FROM job_inputs",
    ],
)
def test_tampered_input_rows_fail_closed(tmp_path: Path, sql: str) -> None:
    store, audit, _ = fx.workspace(tmp_path)
    job = fx.new_job(store)
    store.ingest_job(job, RECORD, key="k", actor="worker")
    conn = sqlite3.connect(tmp_path / "jobs.db")
    conn.execute(sql)
    conn.commit()
    conn.close()
    before = len(audit.iter_entries().entries)
    for action in (
        lambda: store.get_job(job),
        lambda: store.get_input(job),
        store.input_hashes,
        lambda: store.create_job(key="new", actor="owner"),
        store.reconcile,
    ):
        with pytest.raises(JobStoreCorruptError):
            action()
    assert len(audit.iter_entries().entries) == before


def test_consistently_forged_row_still_fails_against_the_audit_log(tmp_path: Path) -> None:
    """Row and its stored commitment both rewritten: only the audit event can catch it."""
    from core.job_store import _commitment

    store, _, _ = fx.workspace(tmp_path)
    job = fx.new_job(store)
    store.ingest_job(job, RECORD, key="k", actor="worker")
    conn = sqlite3.connect(tmp_path / "jobs.db")
    forged = InputRecord("b" * 64, 10, 2, "none")
    conn.execute(
        "UPDATE job_inputs SET input_sha256 = ?, commitment = ?",
        (forged.input_sha256, _commitment(forged)),
    )
    conn.commit()
    conn.close()
    with pytest.raises(JobStoreCorruptError):
        store.get_input(job)


def test_an_input_added_to_a_dummy_ingested_job_fails_closed(tmp_path: Path) -> None:
    from core.job_store import _commitment

    store, _, _ = fx.workspace(tmp_path)
    job = fx.new_job(store)
    store.advance_stage(job, Stage.INGEST, key="k", actor="worker")
    conn = sqlite3.connect(tmp_path / "jobs.db")
    conn.execute(
        "INSERT INTO job_inputs VALUES (?, ?, 10, 2, 0, 'none', 'client_confidential', 1, ?)",
        (job, "a" * 64, _commitment(RECORD)),
    )
    conn.commit()
    conn.close()
    with pytest.raises(JobStoreCorruptError):
        store.get_input(job)


def test_database_rejects_other_sensitivity_and_bad_values(tmp_path: Path) -> None:
    store, _, _ = fx.workspace(tmp_path)
    job = fx.new_job(store)
    store.ingest_job(job, RECORD, key="k", actor="worker")
    conn = sqlite3.connect(tmp_path / "jobs.db")
    for sql in (
        "UPDATE job_inputs SET sensitivity = 'public'",
        "UPDATE job_inputs SET page_count = 1001",
        "UPDATE job_inputs SET encryption = 'none2'",
    ):
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(sql)
    conn.close()


@pytest.mark.parametrize(
    "args",
    [
        ("A" * 64, 1, 1, "none"),
        ("a" * 64, 0, 1, "none"),
        ("a" * 64, True, 1, "none"),
        ("a" * 64, 1, 1001, "none"),
        ("a" * 64, 1, 1, "unsupported"),
    ],
)
def test_input_record_validation(args: tuple) -> None:
    with pytest.raises(InvalidJobRequest):
        InputRecord(*args)


def test_rejection_events_require_an_existing_job_and_a_plain_code(tmp_path: Path) -> None:
    store, audit, _ = fx.workspace(tmp_path)
    job = fx.new_job(store)
    with pytest.raises(JobStoreError):
        store.record_ingest_rejection("j" + "0" * 31, code="x", actor="worker")
    with pytest.raises(InvalidJobRequest):
        store.record_ingest_rejection(job, code="Acme Traders", actor="worker")
    store.record_ingest_rejection(job, code="not_a_pdf", actor="worker")
    store.append_anchor("start")
    store.reconcile()
    assert len(events(audit, "ingest.rejected")) == 1


def test_migration_two_applies_on_a_version_one_database(tmp_path: Path) -> None:
    path = tmp_path / "jobs.db"
    conn = sqlite3.connect(path, isolation_level=None)
    apply_migrations(conn, MIGRATIONS[:1], now="2026-12-27T00:00:00.000000Z")
    conn.close()
    store = JobStore(path, fx.make_store(tmp_path)[1], workspace=tmp_path)
    job = fx.new_job(store)
    stage(tmp_path, job)
    store.ingest_job(job, RECORD, key="k", actor="worker")
    assert store.status().schema_version == MIGRATIONS[-1].version
    assert store.get_input(job).page_count == 2


def test_confirmation_pending_is_recoverable(tmp_path: Path, monkeypatch) -> None:
    store, _, config = fx.workspace(tmp_path)
    job, data = fx.new_job(store), fx.pdf()
    real = JobStore._confirm

    def busy(self: JobStore, job_id: str, n: int) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(JobStore, "_confirm", busy)
    with pytest.raises(ConfirmationPending):
        ingest_pdf(store, job, io.BytesIO(data), config=config)
    monkeypatch.setattr(JobStore, "_confirm", real)
    assert ingest_pdf(store, job, io.BytesIO(data), config=config).page_count == 1
    assert all(t.confirmed for t in store.transitions(job))
