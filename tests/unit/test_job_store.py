from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

import pytest

from core.audit import verify_chain
from core.job_store import (
    ACTORS,
    InvalidJobRequest,
    JobNotFound,
    JobReason,
    JobStore,
    JobStoreCorruptError,
    Stage,
    _idem,
    _reason_hash,
    _request,
)
from core.state_machine import (
    MAX_RETRIES,
    IdempotencyConflict,
    IllegalTransition,
    JobState,
    RetryLimitExceeded,
)
from tests.support import simulated_human
from tests.support.job_fixtures import FakeClock, SimulatedCrash, make_store

S = JobState
RAW_KEY = "owner-supplied-secret-key-123"


def walk(store: JobStore, job_id: str, upto: Stage) -> None:
    for stage in (Stage.INGEST, Stage.EXTRACT, Stage.VERIFY, Stage.REVIEW_READY):
        store.advance_stage(job_id, stage, key=f"{job_id}-{stage.value}", actor="worker")
        if stage is upto:
            return


def test_create_and_walk_to_review(tmp_path: Path) -> None:
    store, audit = make_store(tmp_path)
    job = store.create_job(key=RAW_KEY, actor="owner")
    assert job.state is S.CREATED and job.transitions == 1
    walk(store, job.job_id, Stage.REVIEW_READY)
    assert store.get_job(job.job_id).state is S.NEEDS_REVIEW
    assert verify_chain(audit.path).ok
    assert all(t.confirmed for t in store.transitions(job.job_id))


def test_unknown_job_and_bad_inputs(tmp_path: Path) -> None:
    store, _ = make_store(tmp_path)
    with pytest.raises(JobNotFound):
        store.get_job("jmissing")
    with pytest.raises(JobNotFound):
        store.advance_stage("jmissing", Stage.INGEST, key="k1", actor="worker")
    for bad in ("", " bad", "a" * 129, "has space", "../x"):
        with pytest.raises(InvalidJobRequest):
            store.create_job(key=bad, actor="owner")
    with pytest.raises(InvalidJobRequest):
        store.create_job(key="k1", actor="root")
    with pytest.raises(InvalidJobRequest):
        store.get_job("../etc")


def test_illegal_transitions_fail_and_leave_no_trace(tmp_path: Path) -> None:
    store, audit = make_store(tmp_path)
    job = store.create_job(key="k1", actor="owner")
    before = verify_chain(audit.path).entries
    with pytest.raises(IllegalTransition):
        store.advance_stage(job.job_id, Stage.EXTRACT, key="k2", actor="worker")  # skips ahead
    with pytest.raises(IllegalTransition):
        store.advance_stage(job.job_id, Stage.EXPORT, key="k3", actor="worker")  # not approved
    assert verify_chain(audit.path).entries == before
    assert store.get_job(job.job_id).transitions == 1
    assert store._conn.execute("SELECT count(*) FROM pending_ops").fetchone()[0] == 0


def test_replay_is_idempotent_and_conflict_is_refused(tmp_path: Path) -> None:
    store, audit = make_store(tmp_path)
    job = store.create_job(key=RAW_KEY, actor="owner")
    again = store.create_job(key=RAW_KEY, actor="owner")
    assert again == job
    first = store.advance_stage(job.job_id, Stage.INGEST, key="step-1", actor="worker")
    entries = verify_chain(audit.path).entries
    assert store.advance_stage(job.job_id, Stage.INGEST, key="step-1", actor="worker") == first
    assert verify_chain(audit.path).entries == entries  # no duplicate event
    assert store.get_job(job.job_id).transitions == 2
    with pytest.raises(IdempotencyConflict):  # same key, different request
        store.advance_stage(job.job_id, Stage.INGEST, key="step-1", actor="owner")
    with pytest.raises(IdempotencyConflict):
        store.cancel_job(
            job.job_id, key="step-1", reason=JobReason.CANCELLED_BY_OWNER, actor="owner"
        )


def test_raw_keys_and_reasons_never_reach_storage(tmp_path: Path) -> None:
    store, audit = make_store(tmp_path)
    job = store.create_job(key=RAW_KEY, actor="owner")
    store.fail_job(job.job_id, JobReason.STAGE_ERROR, key=RAW_KEY + "-f", actor="worker")
    store.close()
    blobs = [audit.path.read_bytes()] + [
        p.read_bytes() for p in tmp_path.iterdir() if p.name.startswith("jobs.db")
    ]
    for blob in blobs:
        assert RAW_KEY.encode() not in blob
    assert b"stage_error" not in audit.path.read_bytes()  # the audit carries only a hash
    with sqlite3.connect(
        tmp_path / "jobs.db"
    ) as conn:  # the database holds only allowlisted values
        stored = {r[0] for r in conn.execute("SELECT reason FROM job_transitions") if r[0]}
    assert stored <= {r.value for r in JobReason}


def test_hash_vectors_are_domain_separated() -> None:
    assert _idem("j1", "k") != _idem("j2", "k")  # same raw key, unrelated per job
    assert _idem("j1", "k") != _request("j1", S.CREATED, None, "owner")
    assert _reason_hash(JobReason.STAGE_ERROR) != _reason_hash(JobReason.RETRY_REQUESTED)
    assert len(_idem("j1", "k")) == 64


def test_reason_shapes(tmp_path: Path) -> None:
    store, _ = make_store(tmp_path)
    job = store.create_job(key="k1", actor="owner")
    for reason in (JobReason.RETRY_REQUESTED, JobReason.CANCELLED_BY_OWNER):
        with pytest.raises(InvalidJobRequest):
            store.fail_job(job.job_id, reason, key="kf", actor="worker")
    failed = store.fail_job(job.job_id, JobReason.WORKER_INTERRUPTED, key="kf", actor="worker")
    assert failed.state is S.FAILED


def test_cancel_matrix(tmp_path: Path) -> None:
    store, _ = make_store(tmp_path)
    allowed = {
        (JobReason.CANCELLED_BY_OWNER, "owner"),
        (JobReason.CANCELLED_BY_SYSTEM, "system"),
        (JobReason.CANCELLED_BY_SYSTEM, "worker"),
    }
    job = store.create_job(key="k1", actor="owner")
    for reason in JobReason:
        for actor in sorted(ACTORS):
            if (reason, actor) in allowed:
                continue
            with pytest.raises(InvalidJobRequest):
                store.cancel_job(job.job_id, key="kc", reason=reason, actor=actor)
    assert store.get_job(job.job_id).state is S.CREATED


@pytest.mark.parametrize(
    "upto", [None, Stage.INGEST, Stage.EXTRACT, Stage.VERIFY, Stage.REVIEW_READY]
)
def test_cancel_from_every_cancellable_state_is_terminal(
    tmp_path: Path, upto: Stage | None
) -> None:
    store, _ = make_store(tmp_path)
    job = store.create_job(key="k1", actor="owner")
    if upto is not None:
        walk(store, job.job_id, upto)
    cancelled = store.cancel_job(
        job.job_id, key="kc", reason=JobReason.CANCELLED_BY_OWNER, actor="owner"
    )
    assert cancelled.state is S.CANCELLED
    with pytest.raises(IllegalTransition):  # advance on a cancelled job is refused
        store.advance_stage(job.job_id, Stage.INGEST, key="after", actor="worker")
    store.close()
    reopened, _ = make_store(tmp_path)  # persists across restarts
    assert reopened.get_job(job.job_id).state is S.CANCELLED


def test_cancel_from_approved_and_failed_and_not_from_exported(tmp_path: Path) -> None:
    store, audit = make_store(tmp_path)
    a = store.create_job(key="ka", actor="owner")
    walk(store, a.job_id, Stage.REVIEW_READY)
    simulated_human.approve(tmp_path / "jobs.db", audit, a.job_id)
    assert (
        store.cancel_job(
            a.job_id, key="kc", reason=JobReason.CANCELLED_BY_SYSTEM, actor="system"
        ).state
        is S.CANCELLED
    )
    f = store.create_job(key="kf", actor="owner")
    store.fail_job(f.job_id, JobReason.STAGE_ERROR, key="kf1", actor="worker")
    assert (
        store.cancel_job(
            f.job_id, key="kc2", reason=JobReason.CANCELLED_BY_OWNER, actor="owner"
        ).state
        is S.CANCELLED
    )
    e = store.create_job(key="ke", actor="owner")
    walk(store, e.job_id, Stage.REVIEW_READY)
    simulated_human.approve(tmp_path / "jobs.db", audit, e.job_id)
    store.advance_stage(e.job_id, Stage.EXPORT, key="exp", actor="worker")
    with pytest.raises(IllegalTransition):
        store.cancel_job(e.job_id, key="kc3", reason=JobReason.CANCELLED_BY_OWNER, actor="owner")


def test_checkpoints_follow_transition_pairs_and_not_retries(tmp_path: Path) -> None:
    store, _ = make_store(tmp_path)
    job = store.create_job(key="k1", actor="owner")
    store.advance_stage(job.job_id, Stage.INGEST, key="s1", actor="worker")
    store.fail_job(job.job_id, JobReason.STAGE_ERROR, key="f1", actor="worker")
    assert store.checkpoints(job.job_id) == ((2, "ingest"),)  # failure writes none
    store.retry_job(job.job_id, key="r1", actor="worker")  # retry writes none
    assert store.get_job(job.job_id).state is S.INGESTED
    assert store.checkpoints(job.job_id) == ((2, "ingest"),)
    store.advance_stage(job.job_id, Stage.EXTRACT, key="s2", actor="worker")
    assert store.checkpoints(job.job_id) == ((2, "ingest"), (5, "extract"))


def test_retry_budget_is_enforced(tmp_path: Path) -> None:
    store, _ = make_store(tmp_path)
    job = store.create_job(key="k1", actor="owner")
    for i in range(MAX_RETRIES):
        store.fail_job(job.job_id, JobReason.STAGE_ERROR, key=f"f{i}", actor="worker")
        store.retry_job(job.job_id, key=f"r{i}", actor="worker")
    store.fail_job(job.job_id, JobReason.STAGE_ERROR, key="flast", actor="worker")
    with pytest.raises(RetryLimitExceeded):
        store.retry_job(job.job_id, key="rlast", actor="worker")


def test_there_is_no_stage_that_approves(tmp_path: Path) -> None:
    assert not any("APPROVED" in stage.name for stage in Stage)
    store, _ = make_store(tmp_path)
    job = store.create_job(key="k1", actor="owner")
    walk(store, job.job_id, Stage.REVIEW_READY)
    for stage in Stage:
        if stage is Stage.EXPORT:
            continue
        with pytest.raises(IllegalTransition):
            store.advance_stage(job.job_id, stage, key=f"x-{stage.value}", actor="owner")
    with pytest.raises(IllegalTransition):
        store.advance_stage(job.job_id, Stage.EXPORT, key="x-export", actor="owner")
    assert store.get_job(job.job_id).state is S.NEEDS_REVIEW


def test_writer_order_pending_then_audit_then_rows_then_confirmation(tmp_path: Path) -> None:
    seen: list[str] = []
    store, audit = make_store(tmp_path, fault_hook=seen.append)
    store.create_job(key="k1", actor="owner")
    assert seen == [
        "after_phase1",
        "after_audit_append",
        "before_commit",
        "after_commit",
        "after_confirm_append",
    ]
    actions = [e.action for e in audit.iter_entries().entries]
    assert actions == ["job.created", "job.store.committed"]


def test_clock_is_read_once_per_phase_under_the_lock(tmp_path: Path) -> None:
    clock = FakeClock()
    store, _ = make_store(tmp_path, clock=clock)
    clock.calls = 0
    store.create_job(key="k1", actor="owner")
    # phase 1 and phase 2 each read the injected clock once; the audit log reads it per append
    # (job event and confirmation); the store never reads wall-clock time itself.
    assert clock.calls == 4


def test_concurrent_writers_never_fork_the_chain(tmp_path: Path) -> None:
    first, audit = make_store(tmp_path)
    jobs = [first.create_job(key=f"seed-{i}", actor="owner") for i in range(4)]
    errors: list[BaseException] = []

    def work(job_id: str, n: int) -> None:
        try:
            with JobStore(tmp_path / "jobs.db", audit, workspace=tmp_path) as store:
                for stage in (Stage.INGEST, Stage.EXTRACT, Stage.VERIFY, Stage.REVIEW_READY):
                    store.advance_stage(job_id, stage, key=f"t{n}-{stage.value}", actor="worker")
        except BaseException as exc:  # noqa: BLE001  (collected and asserted below)
            errors.append(exc)

    threads = [threading.Thread(target=work, args=(j.job_id, i)) for i, j in enumerate(jobs)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert errors == []
    assert all(first.get_job(j.job_id).state is S.NEEDS_REVIEW for j in jobs)
    assert verify_chain(audit.path).ok
    assert first.reconcile().aborted == 0


def test_corrupt_row_is_refused_on_load(tmp_path: Path) -> None:
    store, _ = make_store(tmp_path)
    job = store.create_job(key="k1", actor="owner")
    raw = sqlite3.connect(tmp_path / "jobs.db", isolation_level=None)
    raw.execute("PRAGMA ignore_check_constraints=ON")
    raw.execute(
        "UPDATE jobs SET state = 'FAILED', failed_from = NULL WHERE job_id = ?", (job.job_id,)
    )
    raw.close()
    with pytest.raises(JobStoreCorruptError):
        store.get_job(job.job_id)


def test_crash_leaves_no_partial_commit_and_rerun_succeeds(tmp_path: Path) -> None:
    def hook(point: str) -> None:
        if point == "before_commit":
            raise SimulatedCrash

    store, audit = make_store(tmp_path, fault_hook=hook)
    with pytest.raises(SimulatedCrash):
        store.create_job(key="k1", actor="owner")
    store.close()
    fresh, _ = make_store(tmp_path)
    assert fresh.reconcile().aborted == 1  # positive evidence: pending row with the same intent
    job = fresh.create_job(key="k1", actor="owner")  # same key: nothing committed, so it commits
    assert job.state is S.CREATED
    assert verify_chain(audit.path).ok
