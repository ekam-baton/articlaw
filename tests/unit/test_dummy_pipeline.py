from __future__ import annotations

from pathlib import Path

import pytest

from core.audit import AuditLog
from core.dummy_pipeline import StageFailure, run_pipeline
from core.job_store import JobStore, Stage
from core.state_machine import MAX_RETRIES, JobState, RetryLimitExceeded
from tests.support.job_fixtures import SimulatedCrash, crash_at, make_store
from tests.support.simulated_human import approve

S = JobState


def test_created_to_exported_through_simulated_human(tmp_path: Path) -> None:
    store, audit = make_store(tmp_path)
    job = store.create_job(key="k1", actor="owner")
    assert run_pipeline(store, job.job_id).state is S.NEEDS_REVIEW
    approve(tmp_path / "jobs.db", audit, job.job_id)
    assert run_pipeline(store, job.job_id).state is S.EXPORTED
    assert store.get_job(job.job_id).transitions == 7
    assert store.reconcile().aborted == 0
    assert audit.iter_entries().head_seq == 13  # every transition has an event + confirmation
    assert all(t.confirmed for t in store.transitions(job.job_id))


def test_pipeline_rerun_is_a_noop_and_stops_at_review(tmp_path: Path) -> None:
    store, _ = make_store(tmp_path)
    job = store.create_job(key="k1", actor="owner")
    first = run_pipeline(store, job.job_id)
    second = run_pipeline(store, job.job_id)
    assert first == second and second.transitions == 5


def test_interrupted_pipeline_resumes_without_duplicates(tmp_path: Path) -> None:
    store, audit = make_store(tmp_path)
    job = store.create_job(key="k1", actor="owner")
    store.close()
    crashing, _ = make_store(tmp_path, fault_hook=crash_at("before_commit"))
    with pytest.raises(SimulatedCrash):
        run_pipeline(crashing, job.job_id)
    crashing.close()
    fresh, _ = make_store(tmp_path)
    fresh.reconcile()
    assert run_pipeline(fresh, job.job_id).state is S.NEEDS_REVIEW
    assert fresh.get_job(job.job_id).transitions == 5
    assert audit.iter_entries().head_seq > 0


def test_stage_failure_fails_the_job_then_rerun_retries(tmp_path: Path) -> None:
    store, _ = make_store(tmp_path)
    job = store.create_job(key="k1", actor="owner")
    calls = {"n": 0}

    def flaky(stage: Stage) -> None:
        if stage is Stage.EXTRACT:
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("boom secret-detail")

    with pytest.raises(StageFailure):
        run_pipeline(store, job.job_id, before_stage=flaky)
    assert store.get_job(job.job_id).state is S.FAILED
    assert run_pipeline(store, job.job_id, before_stage=flaky).state is S.NEEDS_REVIEW
    raw = (tmp_path / "audit.log").read_bytes() + (tmp_path / "jobs.db").read_bytes()
    assert b"secret-detail" not in raw


def test_retry_limit_ends_in_a_clear_failure(tmp_path: Path) -> None:
    """The initial attempt plus MAX_RETRIES retries all fail; the next run refuses, clearly."""
    store, audit = make_store(tmp_path)
    job = store.create_job(key="k1", actor="owner")
    attempts = {"n": 0}

    def always_fail(stage: Stage) -> None:
        attempts["n"] += 1
        raise RuntimeError("never succeeds")

    for expected_retries in range(MAX_RETRIES + 1):
        with pytest.raises(StageFailure):
            run_pipeline(store, job.job_id, before_stage=always_fail)
        view = store.get_job(job.job_id)
        assert view.state is S.FAILED
        assert view.retries == expected_retries
    assert attempts["n"] == MAX_RETRIES + 1

    with pytest.raises(RetryLimitExceeded):  # the budget is exhausted: no further attempt runs
        run_pipeline(store, job.job_id, before_stage=always_fail)
    assert attempts["n"] == MAX_RETRIES + 1
    view = store.get_job(job.job_id)
    assert (view.state, view.retries) == (S.FAILED, MAX_RETRIES)
    assert store.reconcile().aborted == 0
    assert audit.iter_entries().entries


def test_cancelled_job_is_not_advanced(tmp_path: Path) -> None:
    from core.job_store import JobReason

    store, _ = make_store(tmp_path)
    job = store.create_job(key="k1", actor="owner")
    store.cancel_job(job.job_id, key="c", reason=JobReason.CANCELLED_BY_OWNER, actor="owner")
    assert run_pipeline(store, job.job_id).state is S.CANCELLED


def test_audit_chain_verifies_after_everything(tmp_path: Path) -> None:
    store, audit = make_store(tmp_path)
    job = store.create_job(key="k1", actor="owner")
    run_pipeline(store, job.job_id)
    approve(tmp_path / "jobs.db", audit, job.job_id)
    run_pipeline(store, job.job_id)
    assert isinstance(store, JobStore)
    assert AuditLog(tmp_path / "audit.log").iter_entries().entries
