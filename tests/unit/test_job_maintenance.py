"""T-006B maintenance mode: nothing is written or audited while it is active."""

from __future__ import annotations

from pathlib import Path

import pytest

from core.job_store import (
    JobReason,
    JobStore,
    MaintenanceMode,
    MaintenanceRefused,
    Stage,
    WorkerRunning,
)
from tests.support import ingest_fixtures as fx


class FakeLock:
    def __init__(self, *, held_elsewhere: bool = False) -> None:
        self.held_elsewhere = held_elsewhere
        self.held = False

    def acquire(self) -> bool:
        if self.held_elsewhere or self.held:
            return False
        self.held = True
        return True

    def release(self) -> None:
        self.held = False


def _setup(tmp_path: Path):
    store, audit, _config = fx.workspace(tmp_path)
    job_id = fx.new_job(store)
    return store, audit, job_id


def _entries(audit) -> int:
    return len(audit.iter_entries().entries)


def test_every_write_is_refused_and_nothing_is_audited(tmp_path: Path) -> None:
    store, audit, job_id = _setup(tmp_path)
    lock = FakeLock()
    store.enter_maintenance(lock)
    assert not lock.held and store.maintenance_active()
    before = (_entries(audit), store.head(), store.get_job(job_id))

    writes = [
        lambda: store.create_job(key="k2", actor="owner"),
        lambda: store.advance_stage(job_id, Stage.INGEST, key="k3", actor="worker"),
        lambda: store.fail_job(job_id, JobReason.STAGE_ERROR, key="k4", actor="worker"),
        lambda: store.cancel_job(
            job_id, key="k5", reason=JobReason.CANCELLED_BY_OWNER, actor="owner"
        ),
        lambda: store.record_ingest_rejection(job_id, code="not_a_pdf", actor="worker"),
        lambda: store.append_anchor("start"),
        store.reconcile,
    ]
    for write in writes:
        with pytest.raises(MaintenanceMode):
            write()

    assert (_entries(audit), store.head(), store.get_job(job_id)) == before
    assert store.status().pending_operations == 0


def test_it_survives_a_restart_and_exit_restores_writes(tmp_path: Path) -> None:
    store, audit, job_id = _setup(tmp_path)
    store.enter_maintenance(FakeLock())
    path, workspace = store._path, store.workspace
    store.close()

    with JobStore(path, audit, workspace=workspace) as reopened:
        assert reopened.status().maintenance_active
        entries = _entries(audit)
        reopened.exit_maintenance()
        assert _entries(audit) == entries
        reopened.advance_stage(job_id, Stage.INGEST, key="after", actor="worker")


def test_entry_is_refused_while_a_worker_runs(tmp_path: Path) -> None:
    store, _audit, _job = _setup(tmp_path)
    with pytest.raises(WorkerRunning):
        store.enter_maintenance(FakeLock(held_elsewhere=True))
    assert not store.maintenance_active()


@pytest.mark.parametrize(
    "unfinished",
    [
        "UPDATE job_transitions SET conf_state = 0",
        "INSERT INTO pending_ops VALUES (printf('%064d', 1), printf('%064d', 2), 'j', 'now')",
    ],
)
def test_entry_is_refused_with_unfinished_operations(tmp_path: Path, unfinished: str) -> None:
    store, _audit, _job = _setup(tmp_path)
    store._conn.execute(unfinished)
    lock = FakeLock()
    with pytest.raises(MaintenanceRefused):
        store.enter_maintenance(lock)
    assert not lock.held and not store.maintenance_active()


def test_double_entry_and_stray_exit_are_refused(tmp_path: Path) -> None:
    store, _audit, _job = _setup(tmp_path)
    with pytest.raises(MaintenanceRefused):
        store.exit_maintenance()
    store.enter_maintenance(FakeLock())
    with pytest.raises(MaintenanceRefused):
        store.enter_maintenance(FakeLock())


def test_status_probes_the_lock_and_releases_it(tmp_path: Path) -> None:
    store, _audit, _job = _setup(tmp_path)
    free = FakeLock()
    assert store.status(free).worker_lock_held is False and not free.held
    assert store.status(FakeLock(held_elsewhere=True)).worker_lock_held is True
    status = store.status()
    assert status.worker_lock_held is None and status.head == store.head()
    assert status.unconfirmed_rows == 0
