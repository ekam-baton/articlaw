"""T-010 job-store commit tests: atomic success/failure and crash recovery."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from core.job_store import (
    IdempotencyConflict,
    InputRecord,
    JobReason,
    JobStore,
    PageCommit,
    PayloadCommit,
)
from core.pdf.models import ExtractionResult, PageExtraction
from core.pdf.payload import dump_extraction, load_extraction
from core.state_machine import JobState
from tests.support import ingest_fixtures as fx
from tests.support.job_fixtures import SimulatedCrash
from tests.support.ocr_fixtures import t009_extraction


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
    loaded = load_extraction(
        extraction.payload, expected_sha256=extraction.payload_sha256
    )
    assert loaded.pages[0].text == "OCR-ONLY"

    again = store.commit_ocr_result(
        job_id, key="ocr-k", actor="worker", pages=pages, payload=payload
    )
    assert again.state is JobState.EXTRACTED

    changed_blob = payload.payload + b" "
    changed_sha = hashlib.sha256(changed_blob).hexdigest()
    changed = PayloadCommit(view.input_sha256, 2, changed_sha, changed_blob)
    with pytest.raises(IdempotencyConflict):
        store.commit_ocr_result(
            job_id, key="ocr-k", actor="worker", pages=pages, payload=changed
        )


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