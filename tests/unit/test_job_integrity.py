# ruff: noqa: S608  (constant test fixtures, not user input)
"""Reconciliation validates the complete persisted job state, not just row/audit pairs (R3 #1),
and the audit markers it relies on (R3 #3). Every case tampers with SQLite or the audit log
directly and must fail closed with no audit event appended."""

from __future__ import annotations

import secrets
import sqlite3
from pathlib import Path

import pytest

from core.audit import AuditLog
from core.dummy_pipeline import StageFailure, run_pipeline
from core.job_store import JobReason, JobStore, JobStoreCorruptError
from core.state_machine import JobState
from tests.support.job_fixtures import SimulatedCrash, crash_at, make_store
from tests.support.simulated_human import approve

S = JobState
H = "e" * 64


def build(tmp_path: Path) -> tuple[JobStore, AuditLog, str]:
    store, audit = make_store(tmp_path)
    job = store.create_job(key="k1", actor="owner")
    assert run_pipeline(store, job.job_id).state is S.NEEDS_REVIEW
    return store, audit, job.job_id


def tamper(tmp_path: Path, *statements: str) -> None:
    raw = sqlite3.connect(tmp_path / "jobs.db", isolation_level=None)
    raw.execute("PRAGMA ignore_check_constraints=ON")
    raw.execute("PRAGMA foreign_keys=OFF")
    for sql in statements:
        raw.execute(sql)
    raw.close()


def raw_history(tmp_path: Path, job_id: str) -> list[tuple[int, str]]:
    """Transitions read straight from SQLite (the public API now refuses corrupt jobs)."""
    with sqlite3.connect(tmp_path / "jobs.db") as conn:
        rows = conn.execute(
            "SELECT n, to_state FROM job_transitions WHERE job_id = ? ORDER BY n", (job_id,)
        ).fetchall()
    return [(int(r[0]), str(r[1])) for r in rows]


def count(audit: AuditLog) -> int:
    return len(audit.iter_entries().entries)


def test_direct_edit_to_approved_fails_closed_and_cannot_be_exported(tmp_path: Path) -> None:
    store, audit, job_id = build(tmp_path)
    before = count(audit)
    tamper(tmp_path, f"UPDATE jobs SET state = 'APPROVED' WHERE job_id = '{job_id}'")

    with pytest.raises(JobStoreCorruptError):
        store.reconcile()
    assert count(audit) == before  # no audit event appended

    with pytest.raises(JobStoreCorruptError):  # the pipeline cannot export it either
        run_pipeline(store, job_id)
    assert count(audit) == before
    with pytest.raises(JobStoreCorruptError):  # reads refuse corrupt state too
        store.get_job(job_id)
    history = raw_history(tmp_path, job_id)
    assert history[-1][1] == "NEEDS_REVIEW" and len(history) == 5
    assert all(state != "EXPORTED" for _, state in history)


def test_forged_approval_row_without_an_audit_event_is_refused(tmp_path: Path) -> None:
    store, audit, job_id = build(tmp_path)
    before = count(audit)
    tamper(
        tmp_path,
        "INSERT INTO job_transitions (job_id, n, from_state, to_state, reason, actor, idem,"
        " request, base, intent, audit_seq, audit_entry_hash, conf_state, committed_at)"
        f" VALUES ('{job_id}', 6, 'NEEDS_REVIEW', 'APPROVED', NULL, 'system', '{H}', '{H}',"
        f" '{H}', '{H}', 99, '{H}', 1, '2026-01-01T00:00:00Z')",
        f"UPDATE jobs SET state = 'APPROVED', n = 6, last_idem = '{H}' WHERE job_id = '{job_id}'",
    )
    with pytest.raises(JobStoreCorruptError):
        store.reconcile()
    with pytest.raises(JobStoreCorruptError):
        run_pipeline(store, job_id)
    assert count(audit) == before


@pytest.mark.parametrize(
    "statements",
    [
        pytest.param(["UPDATE jobs SET state = 'EXPORTED'"], id="jobs-state-exported"),
        pytest.param(["UPDATE jobs SET state = 'VERIFIED'"], id="jobs-state-rolled-back"),
        pytest.param(["UPDATE jobs SET retries = 2"], id="retries"),
        pytest.param(["UPDATE jobs SET failed_from = 'INGESTED'"], id="failed-from"),
        pytest.param(["UPDATE jobs SET last_reason = 'stage_error'"], id="last-reason"),
        pytest.param([f"UPDATE jobs SET last_idem = '{H}'"], id="last-idem"),
        pytest.param(["UPDATE jobs SET n = 9"], id="job-counter"),
        pytest.param(["UPDATE job_transitions SET n = 7 WHERE n = 5"], id="number-gap"),
        pytest.param(
            [
                "DELETE FROM job_transitions WHERE n = 3",
                "UPDATE job_transitions SET n = n - 1 WHERE n > 3",
            ],
            id="renumbered-after-deletion",
        ),
        pytest.param(
            ["UPDATE job_transitions SET from_state = 'VERIFIED' WHERE n = 3"], id="from-state"
        ),
        pytest.param(
            ["UPDATE job_transitions SET from_state = 'CREATED' WHERE n = 1"], id="first-from-state"
        ),
        pytest.param(
            ["UPDATE job_transitions SET reason = 'cancelled_by_owner' WHERE n = 2"],
            id="unexpected-reason",
        ),
        pytest.param(["DELETE FROM job_transitions WHERE n = 3"], id="missing-middle-transition"),
        pytest.param(["DELETE FROM job_transitions WHERE n = 5"], id="missing-last-transition"),
        pytest.param(["DELETE FROM checkpoints WHERE transition_n = 2"], id="checkpoint-missing"),
        pytest.param(
            ["UPDATE checkpoints SET stage = 'export' WHERE transition_n = 2"],
            id="checkpoint-wrong-stage",
        ),
        pytest.param(
            [
                "INSERT INTO checkpoints (job_id, transition_n, stage, committed_at)"
                " SELECT job_id, 1, 'ingest', committed_at FROM job_transitions WHERE n = 1"
            ],
            id="checkpoint-extra",
        ),
        pytest.param(
            [
                "INSERT INTO jobs (job_id, state, retries, failed_from, last_reason, last_idem, n)"
                f" VALUES ('jorphan', 'CREATED', 0, NULL, NULL, '{H}', 1)"
            ],
            id="orphan-job",
        ),
        pytest.param(["DELETE FROM jobs"], id="transitions-without-job"),
        pytest.param(
            [
                "INSERT INTO checkpoints (job_id, transition_n, stage, committed_at)"
                " VALUES ('jghost', 1, 'ingest', '2026-01-01T00:00:00Z')"
            ],
            id="orphan-checkpoint",
        ),
    ],
)
def test_inconsistent_persisted_state_fails_closed(tmp_path: Path, statements: list[str]) -> None:
    store, audit, _job_id = build(tmp_path)
    before = count(audit)
    tamper(tmp_path, *statements)
    with pytest.raises(JobStoreCorruptError):
        store.reconcile()
    assert count(audit) == before


def test_retry_metadata_is_replayed_from_history(tmp_path: Path) -> None:
    store, audit = make_store(tmp_path)
    job = store.create_job(key="k1", actor="owner")
    store.fail_job(job.job_id, JobReason.STAGE_ERROR, key="f1", actor="worker")
    store.retry_job(job.job_id, key="r1", actor="worker")
    assert store.get_job(job.job_id).retries == 1
    assert store.reconcile().aborted == 0  # a genuine retry history validates
    before = count(audit)
    tamper(tmp_path, "UPDATE jobs SET retries = 0")
    with pytest.raises(JobStoreCorruptError):
        store.reconcile()
    assert count(audit) == before


def test_retry_transition_has_no_checkpoint_and_one_is_refused(tmp_path: Path) -> None:
    store, audit = make_store(tmp_path)
    job = store.create_job(key="k1", actor="owner")

    def fail_once(stage: object) -> None:
        raise RuntimeError("x")

    with pytest.raises(StageFailure):
        run_pipeline(store, job.job_id, prepare_stage=fail_once)  # type: ignore[arg-type]
    store.retry_job(job.job_id, key="r1", actor="worker")
    before = count(audit)
    tamper(
        tmp_path,
        "INSERT INTO checkpoints (job_id, transition_n, stage, committed_at)"
        f" VALUES ('{job.job_id}', 3, 'ingest', '2026-01-01T00:00:00Z')",
    )
    with pytest.raises(JobStoreCorruptError):
        store.reconcile()
    assert count(audit) == before


def test_tampered_job_is_refused_by_every_writer_without_audit_events(tmp_path: Path) -> None:
    store, audit, job_id = build(tmp_path)
    tamper(tmp_path, "UPDATE jobs SET retries = 3")
    before = count(audit)
    with pytest.raises(JobStoreCorruptError):
        store.cancel_job(job_id, key="c1", reason=JobReason.CANCELLED_BY_OWNER, actor="owner")
    assert count(audit) == before
    assert len(raw_history(tmp_path, job_id)) == 5  # untouched; pending row not left behind


def test_valid_history_including_simulated_approval_validates(tmp_path: Path) -> None:
    store, audit, job_id = build(tmp_path)
    approve(tmp_path / "jobs.db", audit, job_id)
    assert run_pipeline(store, job_id).state is S.EXPORTED
    assert store.reconcile().aborted == 0


# ---------------------------------------------------------------- audit marker validation (#3)


def two_jobs(tmp_path: Path) -> tuple[JobStore, AuditLog, str, str]:
    store, audit = make_store(tmp_path)
    a = store.create_job(key="ka", actor="owner")
    b = store.create_job(key="kb", actor="owner")
    return store, audit, a.job_id, b.job_id


def event_hash(audit: AuditLog, job_id: str, nth: int = 0) -> str:
    mine = [
        e for e in audit.iter_entries().entries if e.job_id == job_id and e.action == "job.created"
    ]
    return mine[nth].entry_hash


def raw_event(
    audit: AuditLog,
    action: str,
    hashes: dict[str, str],
    *,
    actor: str = "system",
    outcome: str | None = "ok",
    job_id: str | None = None,
) -> None:
    audit.append(
        {
            "actor": actor,
            "action": action,
            "job_id": job_id,
            "object_hashes": hashes,
            "outcome": outcome,
        }
    )


def check_fails_closed(store: JobStore, audit: AuditLog) -> None:
    before = count(audit)
    with pytest.raises(JobStoreCorruptError):
        store.reconcile()
    assert count(audit) == before


def pending_event(tmp_path: Path, point: str) -> tuple[JobStore, AuditLog, str, str, str]:
    """Two committed jobs plus a third whose writer crashed at ``point`` (its event is unmatched
    or unconfirmed). Returns store, audit, job a, job b and the crashed job's event hash."""
    store, audit, a, b = two_jobs(tmp_path)
    store.close()
    crashing, _ = make_store(tmp_path, fault_hook=crash_at(point))
    with pytest.raises(SimulatedCrash):
        crashing.create_job(key="kc", actor="owner")
    crashing.close()
    store, audit = make_store(tmp_path)
    return store, audit, a, b, audit.iter_entries().entries[-1].entry_hash


def crashed_job_id(audit: AuditLog) -> str:
    job_id = audit.iter_entries().entries[-1].job_id
    assert job_id is not None
    return job_id


def test_well_formed_confirmation_and_abort_markers_are_accepted(tmp_path: Path) -> None:
    store, audit, _a, _b, target = pending_event(tmp_path, "after_commit")
    raw_event(
        audit, "job.store.committed", {"committed_entry": target}, job_id=crashed_job_id(audit)
    )
    assert store.reconcile().aborted == 0

    second = tmp_path / "second"
    second.mkdir()
    store, audit, _a, _b, target = pending_event(second, "before_commit")
    raw_event(
        audit,
        "job.transition.aborted",
        {"aborted_entry": target},
        outcome="failed",
        job_id=crashed_job_id(audit),
    )
    assert store.reconcile().aborted == 0


@pytest.mark.parametrize(
    "case",
    ["actor", "outcome", "no-job", "other-job", "extra-key", "unknown-target", "anchor-target"],
)
def test_malformed_commit_confirmation_is_refused(tmp_path: Path, case: str) -> None:
    store, audit, a, _b, target = pending_event(tmp_path, "after_commit")
    kwargs: dict[str, object] = {"job_id": crashed_job_id(audit)}
    hashes = {"committed_entry": target}
    if case == "actor":
        kwargs["actor"] = "worker"
    elif case == "outcome":
        kwargs["outcome"] = "failed"
    elif case == "no-job":
        kwargs["job_id"] = None
    elif case == "other-job":
        kwargs["job_id"] = a
    elif case == "extra-key":
        hashes["extra"] = H
    elif case == "unknown-target":
        hashes = {"committed_entry": secrets.token_hex(32)}
    elif case == "anchor-target":
        store.append_anchor("start")
        hashes = {"committed_entry": audit.iter_entries().entries[-1].entry_hash}
    raw_event(audit, "job.store.committed", hashes, **kwargs)  # type: ignore[arg-type]
    check_fails_closed(store, audit)


@pytest.mark.parametrize(
    "case",
    ["actor", "outcome", "no-job", "other-job", "extra-key", "unknown-target", "committed-event"],
)
def test_malformed_aborted_marker_is_refused(tmp_path: Path, case: str) -> None:
    store, audit, a, _b, target = pending_event(tmp_path, "before_commit")
    kwargs: dict[str, object] = {"job_id": crashed_job_id(audit), "outcome": "failed"}
    hashes = {"aborted_entry": target}
    if case == "actor":
        kwargs["actor"] = "owner"
    elif case == "outcome":
        kwargs["outcome"] = "ok"
    elif case == "no-job":
        kwargs["job_id"] = None
    elif case == "other-job":
        kwargs["job_id"] = a
    elif case == "extra-key":
        hashes["extra"] = H
    elif case == "unknown-target":
        hashes = {"aborted_entry": secrets.token_hex(32)}
    elif case == "committed-event":  # a transition that really committed can never be aborted
        hashes = {"aborted_entry": event_hash(audit, a)}
        kwargs["job_id"] = a
    raw_event(audit, "job.transition.aborted", hashes, **kwargs)  # type: ignore[arg-type]
    check_fails_closed(store, audit)


@pytest.mark.parametrize(
    "case", ["actor", "outcome", "has-job", "extra-key", "missing-key", "headchk-stale", "kind"]
)
def test_malformed_anchor_is_refused(tmp_path: Path, case: str) -> None:
    store, audit, a, _b = two_jobs(tmp_path)
    store.reconcile()
    store.append_anchor("start")
    assert store.reconcile().aborted == 0  # a genuine anchor validates
    entries = audit.iter_entries().entries
    from core.job_store import _kind_hash

    hashes = {"lastc": store.head(), "headchk": entries[-1].entry_hash, "akind": _kind_hash("stop")}
    kwargs: dict[str, object] = {}
    if case == "actor":
        kwargs["actor"] = "worker"
    elif case == "outcome":
        kwargs["outcome"] = "failed"
    elif case == "has-job":
        kwargs["job_id"] = a
    elif case == "extra-key":
        hashes["extra"] = H
    elif case == "missing-key":
        del hashes["akind"]
    elif case == "headchk-stale":
        hashes["headchk"] = entries[-2].entry_hash  # a real entry, but not the preceding one
    elif case == "kind":
        hashes["akind"] = H
    raw_event(audit, "job.store.anchor", hashes, **kwargs)  # type: ignore[arg-type]
    check_fails_closed(store, audit)


def test_malformed_transition_event_is_refused(tmp_path: Path) -> None:
    store, audit, a, _b = two_jobs(tmp_path)
    store.reconcile()
    hashes = {"idem": H, "request": H, "lastc": store.head(), "intent": H}
    raw_event(audit, "job.transition.ingested", hashes, actor="stranger", job_id=a)
    check_fails_closed(store, audit)


# ------------------------------------------- correctly hashed forgery (second R3 review)


def forge_approval(
    tmp_path: Path, job_id: str, store: JobStore, audit: AuditLog, variant: str
) -> None:
    """Insert a state-machine-valid APPROVED row with the REAL request hash and make the jobs
    row agree with it. No approval audit event is appended."""
    from core.job_store import _idem, _request

    idem = _idem(job_id, "forged-approval")
    request = _request(job_id, S.APPROVED, None, "system")  # the actual project hashing function
    entries = audit.iter_entries().entries
    if variant == "beyond-the-log":
        seq, entry_hash = entries[-1].seq + 1000, secrets.token_hex(32)
    else:  # point at a genuine but unrelated event (the last commit confirmation)
        seq, entry_hash = entries[-1].seq, entries[-1].entry_hash
    tamper(
        tmp_path,
        "INSERT INTO job_transitions (job_id, n, from_state, to_state, reason, actor, idem,"
        " request, base, intent, audit_seq, audit_entry_hash, conf_state, committed_at)"
        f" VALUES ('{job_id}', 6, 'NEEDS_REVIEW', 'APPROVED', NULL, 'system', '{idem}',"
        f" '{request}', '{store.head()}', '{secrets.token_hex(32)}', {seq}, '{entry_hash}', 1,"
        " '2026-01-01T00:00:00Z')",
        f"UPDATE jobs SET state = 'APPROVED', n = 6, last_idem = '{idem}', failed_from = NULL,"
        f" last_reason = NULL WHERE job_id = '{job_id}'",
    )


def table_snapshot(tmp_path: Path) -> list[tuple[object, ...]]:
    with sqlite3.connect(tmp_path / "jobs.db") as conn:
        rows: list[tuple[object, ...]] = []
        for table in ("jobs", "job_transitions", "checkpoints", "pending_ops"):
            rows += [(table, *r) for r in conn.execute(f"SELECT * FROM {table} ORDER BY 1, 2")]
        return rows


@pytest.mark.parametrize("variant", ["beyond-the-log", "unrelated-genuine-event"])
def test_correctly_hashed_forged_approval_is_rejected(tmp_path: Path, variant: str) -> None:
    store, audit, job_id = build(tmp_path)
    forge_approval(tmp_path, job_id, store, audit, variant)
    # The forgery is internally perfect: the T-003 replay and the jobs row both accept it.
    store._validate_rows(
        job_id,
        [r for r in store._all_rows() if r.job_id == job_id],
    )
    audit_before, db_before = count(audit), table_snapshot(tmp_path)

    with pytest.raises(JobStoreCorruptError):
        store.reconcile()
    with pytest.raises(JobStoreCorruptError):
        run_pipeline(store, job_id)  # would otherwise export
    with pytest.raises(JobStoreCorruptError):
        store.cancel_job(job_id, key="c1", reason=JobReason.CANCELLED_BY_OWNER, actor="owner")

    assert count(audit) == audit_before  # no audit event from any rejected operation
    assert table_snapshot(tmp_path) == db_before  # no export transition, nothing else changed
    assert [state for _, state in raw_history(tmp_path, job_id)][-1] == "APPROVED"  # unchanged


def test_forged_approval_is_rejected_after_reopening(tmp_path: Path) -> None:
    store, audit, job_id = build(tmp_path)
    forge_approval(tmp_path, job_id, store, audit, "beyond-the-log")
    store.close()
    reopened, audit = make_store(tmp_path)
    with pytest.raises(JobStoreCorruptError):
        run_pipeline(reopened, job_id)


def test_legitimate_writers_retries_and_simulated_approval_still_work(tmp_path: Path) -> None:
    store, audit = make_store(tmp_path)
    job = store.create_job(key="k1", actor="owner")
    store.fail_job(job.job_id, JobReason.STAGE_ERROR, key="f1", actor="worker")
    store.retry_job(job.job_id, key="r1", actor="worker")
    assert run_pipeline(store, job.job_id).state is S.NEEDS_REVIEW
    approve(tmp_path / "jobs.db", audit, job.job_id)  # test-only, independent hashing
    assert run_pipeline(store, job.job_id).state is S.EXPORTED
    assert store.reconcile().aborted == 0
    store.close()
    reopened, _ = make_store(tmp_path)  # reopening and reconciling after the fact
    assert reopened.get_job(job.job_id).state is S.EXPORTED
    assert reopened.reconcile().aborted == 0


def test_writer_after_crash_and_reconcile_still_validates(tmp_path: Path) -> None:
    store, _ = make_store(tmp_path, fault_hook=crash_at("after_commit"))
    job_id = None
    with pytest.raises(SimulatedCrash):
        store.create_job(key="k1", actor="owner")
    store.close()
    reopened, audit = make_store(tmp_path)
    reopened.reconcile()
    job_id = audit.iter_entries().entries[0].job_id
    assert job_id is not None
    assert run_pipeline(reopened, job_id).state is S.NEEDS_REVIEW


# ------------------------------- no stage callback before validation (third R3 review)


@pytest.mark.parametrize("variant", ["beyond-the-log", "unrelated-genuine-event"])
def test_forged_approval_never_reaches_a_stage_callback(tmp_path: Path, variant: str) -> None:
    from core.job_store import Stage

    store, audit, job_id = build(tmp_path)
    forge_approval(tmp_path, job_id, store, audit, variant)
    seen: list[Stage] = []
    audit_before, db_before = count(audit), table_snapshot(tmp_path)

    with pytest.raises(JobStoreCorruptError):
        run_pipeline(store, job_id, prepare_stage=seen.append)

    assert seen == []  # not even a callback for EXPORT: validation precedes every callback
    assert Stage.EXPORT not in seen
    assert count(audit) == audit_before  # no new audit event
    assert table_snapshot(tmp_path) == db_before  # no transition, export or pending row


def test_every_public_read_refuses_corrupt_state(tmp_path: Path) -> None:
    store, audit, job_id = build(tmp_path)
    forge_approval(tmp_path, job_id, store, audit, "beyond-the-log")
    before = count(audit)
    for read in (store.get_job, store.transitions, store.checkpoints):
        with pytest.raises(JobStoreCorruptError):
            read(job_id)
    with pytest.raises(JobStoreCorruptError):
        store.retry_job(job_id, key="r", actor="worker")
    assert count(audit) == before


def test_reads_of_unknown_jobs_and_healthy_jobs_are_unchanged(tmp_path: Path) -> None:
    from core.job_store import JobNotFound

    store, audit, job_id = build(tmp_path)
    with pytest.raises(JobNotFound):
        store.get_job("j" + "0" * 31)
    assert store.get_job(job_id).state is S.NEEDS_REVIEW
    assert [t.n for t in store.transitions(job_id)] == [1, 2, 3, 4, 5]
    assert [stage for _, stage in store.checkpoints(job_id)] == [
        "ingest",
        "extract",
        "verify",
        "review_ready",
    ]
    assert not store._conn.in_transaction  # a read leaves no transaction open


def test_a_tamper_after_the_state_was_read_is_caught_by_the_writer(tmp_path: Path) -> None:
    """The remaining window (documented): the state is validated, then SQLite is edited while the
    stage callback runs. That one callback has run, but the writer re-validates under the write
    lock, so nothing commits and no audit event is written."""
    from core.job_store import Stage

    store, audit = make_store(tmp_path)
    job = store.create_job(key="k1", actor="owner")
    audit_before = count(audit)
    seen: list[Stage] = []

    def tamper_during_callback(stage: Stage) -> None:
        seen.append(stage)
        tamper(tmp_path, "UPDATE jobs SET retries = 2")

    with pytest.raises(JobStoreCorruptError):
        run_pipeline(store, job.job_id, prepare_stage=tamper_during_callback)
    assert seen == [Stage.INGEST]
    assert count(audit) == audit_before
    assert len(raw_history(tmp_path, job.job_id)) == 1


def test_pipeline_callbacks_see_only_legitimate_stages(tmp_path: Path) -> None:
    from core.job_store import Stage

    store, audit = make_store(tmp_path)
    job = store.create_job(key="k1", actor="owner")
    seen: list[Stage] = []
    attempts = {"extract": 0}

    def record(stage: Stage) -> None:
        seen.append(stage)
        if stage is Stage.EXTRACT and attempts["extract"] == 0:
            attempts["extract"] += 1
            raise RuntimeError("transient")

    with pytest.raises(StageFailure):
        run_pipeline(store, job.job_id, prepare_stage=record)
    assert run_pipeline(store, job.job_id, prepare_stage=record).state is S.NEEDS_REVIEW
    assert Stage.EXPORT not in seen
    approve(tmp_path / "jobs.db", audit, job.job_id)  # test-only approval
    assert run_pipeline(store, job.job_id, prepare_stage=record).state is S.EXPORTED
    assert Stage.EXPORT not in seen  # export has no callback at all, even after approval
    assert store.reconcile().aborted == 0
