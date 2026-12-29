"""T-010 job-store commit tests: atomic success/failure and crash recovery."""

from __future__ import annotations

import hashlib
from dataclasses import asdict
from pathlib import Path

import pytest

from core.audit import canonical_bytes
from core.job_store import (
    ConcurrentModification,
    IdempotencyConflict,
    InputRecord,
    JobReason,
    JobStore,
    OcrFailureRecord,
    PageCommit,
    PayloadCommit,
)
from core.ocr.models import FakeOcrEngine, NullOcrEngine
from core.ocr.pipeline import run_ocr
from core.pdf.models import ExtractionResult, PageExtraction
from core.pdf.payload import dump_extraction, load_extraction
from core.state_machine import IllegalTransition, JobState
from tests.support import ingest_fixtures as fx
from tests.support.job_fixtures import SimulatedCrash
from tests.support.ocr_fixtures import ocr_page, t009_extraction


def _ocr_job(tmp_path: Path) -> tuple[JobStore, str, object]:
    store, _audit, config = fx.workspace(tmp_path)
    job_id = fx.new_job(store)
    data = fx.pdf(2)
    sha = hashlib.sha256(data).hexdigest()
    input_path = store.workspace / "jobs" / job_id / "input" / f"{sha}.pdf"
    input_path.parent.mkdir(parents=True, exist_ok=True)
    input_path.write_bytes(data)
    store._write(
        job_id,
        "ingest",
        JobState.INGESTED,
        None,
        "worker",
        InputRecord(sha, len(data), 2, "none"),
    )
    view = store.get_input(job_id)
    pages = (
        PageCommit(1, "OCR", "ocr_pending", 612.0, 792.0, 0),
        PageCommit(2, "NATIVE", "pdfminer_text_layer", 612.0, 792.0, 0),
    )
    result = t009_extraction(view.input_sha256, 2, ocr_pages={1})
    blob, payload_sha = dump_extraction(result)
    store.commit_extraction(
        job_id,
        key="native",
        actor="worker",
        pages=pages,
        payload=PayloadCommit(view.input_sha256, 2, payload_sha, blob),
    )
    return store, job_id, view


def _ocr_commits(view: object) -> tuple[tuple[PageCommit, ...], PayloadCommit]:
    pages = (
        PageCommit(1, "OCR", "ocr_ok", 612.0, 792.0, 0),
        PageCommit(2, "NATIVE", "pdfminer_text_layer", 612.0, 792.0, 0),
    )
    result = ExtractionResult(
        view.input_sha256,
        2,
        "fake",
        "test",
        (
            PageExtraction(
                1,
                612.0,
                792.0,
                0,
                (),
                "OCR-ONLY",
                "OCR",
                "ocr_ok",
                "fake",
                "test",
            ),
            PageExtraction(
                2,
                612.0,
                792.0,
                0,
                (),
                "native",
                "NATIVE",
                "pdfminer_text_layer",
                "t009-test",
                "1",
            ),
        ),
    )
    blob, sha = dump_extraction(result)
    return pages, PayloadCommit(view.input_sha256, 2, sha, blob)


def test_ocr_commit_success_is_atomic_idempotent_and_conflicts_on_change(tmp_path: Path) -> None:
    store, job_id, view = _ocr_job(tmp_path)
    pages, payload = _ocr_commits(view)
    job = store.commit_ocr_result(job_id, key="ocr-k", actor="worker", pages=pages, payload=payload)
    assert job.state is JobState.EXTRACTED
    extraction = store.get_extraction(job_id)
    loaded = load_extraction(extraction.payload, expected_sha256=extraction.payload_sha256)
    assert loaded.pages[0].text == "OCR-ONLY"

    again = store.commit_ocr_result(
        job_id, key="ocr-k", actor="worker", pages=pages, payload=payload
    )
    assert again.state is JobState.EXTRACTED

    changed_blob = payload.payload + b" "
    changed_sha = hashlib.sha256(changed_blob).hexdigest()
    changed = PayloadCommit(view.input_sha256, 2, changed_sha, changed_blob)
    with pytest.raises(IdempotencyConflict):
        store.commit_ocr_result(job_id, key="ocr-k", actor="worker", pages=pages, payload=changed)


def test_ocr_commit_failure_is_atomic_and_leaves_no_payload(tmp_path: Path) -> None:
    store, job_id, view = _ocr_job(tmp_path)
    pages = (
        PageCommit(1, "UNUSABLE", "TIMEOUT", 612.0, 792.0, 0),
        PageCommit(2, "NATIVE", "pdfminer_text_layer", 612.0, 792.0, 0),
    )
    job = store.commit_ocr_result(
        job_id, key="ocr-fail", actor="worker", pages=pages, reason=JobReason.WORKER_INTERRUPTED
    )
    assert job.state is JobState.FAILED
    from core.job_store import ExtractionNotFound

    with pytest.raises(ExtractionNotFound):
        store.get_extraction(job_id)
    rows = store._conn.execute(
        "SELECT page, decision, reason_code FROM job_pages WHERE job_id = ? ORDER BY page",
        (job_id,),
    ).fetchall()
    assert rows[0] == (1, "UNUSABLE", "TIMEOUT")
    assert rows[1] == (2, "NATIVE", "pdfminer_text_layer")


def test_ocr_commit_crash_leaves_no_partial_result(tmp_path: Path) -> None:
    def hook(point: str) -> None:
        if point == "after_audit_append":
            raise SimulatedCrash

    store, _audit, config = fx.workspace(tmp_path)
    job_id = fx.new_job(store)
    data = fx.pdf(2)
    sha = hashlib.sha256(data).hexdigest()
    input_path = store.workspace / "jobs" / job_id / "input" / f"{sha}.pdf"
    input_path.parent.mkdir(parents=True, exist_ok=True)
    input_path.write_bytes(data)
    store._write(
        job_id,
        "ingest",
        JobState.INGESTED,
        None,
        "worker",
        InputRecord(sha, len(data), 2, "none"),
    )
    view = store.get_input(job_id)
    pages = (
        PageCommit(1, "OCR", "ocr_pending", 612.0, 792.0, 0),
        PageCommit(2, "NATIVE", "pdfminer_text_layer", 612.0, 792.0, 0),
    )
    result = t009_extraction(view.input_sha256, 2, ocr_pages={1})
    blob, payload_sha = dump_extraction(result)
    store.commit_extraction(
        job_id,
        key="native",
        actor="worker",
        pages=pages,
        payload=PayloadCommit(view.input_sha256, 2, payload_sha, blob),
    )
    old = store.get_extraction(job_id)
    new_pages, new_payload = _ocr_commits(view)
    store._fault_hook = hook
    with pytest.raises(SimulatedCrash):
        store.commit_ocr_result(
            job_id, key="ocr-crash", actor="worker", pages=new_pages, payload=new_payload
        )
    # The job and old extraction must be unchanged after the crash; the retry with the same
    # key completes the same result.
    assert store.get_job(job_id).state is JobState.EXTRACTED
    after = store.get_extraction(job_id)
    assert after.payload_sha256 == old.payload_sha256
    store._fault_hook = None
    store.commit_ocr_result(
        job_id, key="ocr-crash", actor="worker", pages=new_pages, payload=new_payload
    )
    final = store.get_extraction(job_id)
    assert final.payload_sha256 != old.payload_sha256


def test_ocr_commit_conflicts_on_base_change_and_replay(tmp_path: Path) -> None:
    store, job_id, view = _ocr_job(tmp_path)
    pages, payload = _ocr_commits(view)
    store.commit_ocr_result(job_id, key="ocr-k", actor="worker", pages=pages, payload=payload)
    current = store.get_extraction(job_id)

    with pytest.raises(ConcurrentModification):
        store.commit_ocr_result(
            job_id,
            key="ocr-stale",
            actor="worker",
            pages=pages,
            payload=payload,
            expected_payload_sha256="0" * 64,
        )

    with pytest.raises(IdempotencyConflict):
        store.commit_ocr_result(
            job_id, key="ocr-replay", actor="worker", pages=pages, payload=payload
        )

    changed_blob = payload.payload + b" "
    changed_sha = hashlib.sha256(changed_blob).hexdigest()
    changed = PayloadCommit(view.input_sha256, 2, changed_sha, changed_blob)
    job = store.commit_ocr_result(
        job_id,
        key="ocr-changed",
        actor="worker",
        pages=pages,
        payload=changed,
        expected_payload_sha256=current.payload_sha256,
    )
    assert job.state is JobState.EXTRACTED


def test_run_ocr_reports_concurrent_commit_without_overwriting(tmp_path: Path, monkeypatch) -> None:
    store, job_id, _view = _ocr_job(tmp_path)
    old = store.get_extraction(job_id)

    def boom(*args, **kwargs):
        raise ConcurrentModification("the extraction changed since it was read")

    monkeypatch.setattr(store, "commit_ocr_result", boom)
    engine = FakeOcrEngine(
        {
            1: ocr_page(
                1,
                "CONCURRENT",
                (72.0, 72.0, 300.0, 200.0),
                page_units="points",
                page_origin="pdf",
                bbox_units="points",
                bbox_origin="pdf",
            )
        }
    )
    out = run_ocr(store, job_id, engine=engine, key="ocr-live")
    assert not out.success
    assert out.failure is not None
    assert out.failure.reason_code == "CONCURRENT_COMMIT"
    assert out.committed is False
    assert store.get_extraction(job_id).payload_sha256 == old.payload_sha256


def test_ocr_failure_commit_rejects_stale_expected_payload(tmp_path: Path) -> None:
    store, job_id, view = _ocr_job(tmp_path)
    old = store.get_extraction(job_id)
    pages = (
        PageCommit(1, "UNUSABLE", "CRASH", 612.0, 792.0, 0),
        old.pages[1],
    )
    success_pages, success_payload = _ocr_commits(view)
    store.commit_ocr_result(
        job_id,
        key="ocr-success-before-stale-failure",
        actor="worker",
        pages=success_pages,
        payload=success_payload,
    )
    record = OcrFailureRecord(
        job_id=job_id,
        payload_sha256=success_payload.payload_sha256,
        page_number=1,
        reason_code="CRASH",
        engine_id="fake",
        install_hint=None,
        availability="INSTALLED",
        created_at=store._now(),
    )

    with pytest.raises(ConcurrentModification):
        store.commit_ocr_result(
            job_id,
            key="ocr-stale-failure",
            actor="worker",
            pages=pages,
            reason=JobReason.WORKER_INTERRUPTED,
            ocr_failure=record,
            expected_payload_sha256=old.payload_sha256,
        )

    current = store.get_extraction(job_id)
    assert current.payload_sha256 == success_payload.payload_sha256
    assert store.get_ocr_failure(job_id) is None


def test_ocr_failure_is_audit_covered(tmp_path: Path) -> None:
    store, job_id, _view = _ocr_job(tmp_path)
    out = run_ocr(store, job_id, engine=NullOcrEngine(), key="ocr-audit-failure")
    assert not out.success
    record = store.get_ocr_failure(job_id)
    assert record is not None
    expected = hashlib.sha256(canonical_bytes(asdict(record))).hexdigest()
    entries = list(store._audit.iter_entries().entries)
    covered = [entry for entry in entries if entry.object_hashes.get("ocr_failure") == expected]
    assert covered, "the OCR failure record is not present in any audit object hash"


def test_non_ocr_same_state_commit_is_rejected(tmp_path: Path) -> None:
    store, job_id, _view = _ocr_job(tmp_path)
    current = store.get_extraction(job_id)
    payload = PayloadCommit(
        current.input_sha256,
        current.page_count,
        current.payload_sha256,
        current.payload,
    )
    before_transitions = len(store.transitions(job_id))
    with pytest.raises(IllegalTransition):
        store.commit_extraction(
            job_id,
            key="same-state",
            actor="worker",
            pages=current.pages,
            payload=payload,
        )
    assert store.get_job(job_id).state is JobState.EXTRACTED
    assert store.get_extraction(job_id).payload_sha256 == current.payload_sha256
    assert len(store.transitions(job_id)) == before_transitions
