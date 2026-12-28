"""T-010 job-level tests: OCR-only routing, atomic success/failure, retry/conflict."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from core.job_store import (
    ExtractionNotFound,
    IdempotencyConflict,
    InputRecord,
    JobStore,
    PageCommit,
    PayloadCommit,
)
from core.ocr.models import FakeOcrEngine, NullOcrEngine
from core.ocr.pipeline import run_ocr
from core.pdf.payload import dump_extraction, load_extraction
from core.state_machine import JobState
from tests.support import ingest_fixtures as fx
from tests.support.ocr_fixtures import ocr_page, t009_extraction


def _ocr_job(tmp_path: Path) -> tuple[JobStore, str, object]:
    store, audit, config = fx.workspace(tmp_path)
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
    blob, sha = dump_extraction(result)
    store.commit_extraction(
        job_id,
        key="native",
        actor="worker",
        pages=pages,
        payload=PayloadCommit(view.input_sha256, 2, sha, blob),
    )
    return store, job_id, view


def test_ocr_only_replaces_page_and_leaves_native_untouched(tmp_path: Path) -> None:
    store, job_id, view = _ocr_job(tmp_path)
    engine = FakeOcrEngine({1: ocr_page(1, "OCR-ONLY", (72, 72, 300, 200))})
    out = run_ocr(store, job_id, engine=engine, key="ocr-1")
    assert out.success, out.failure
    assert out.job.state is JobState.EXTRACTED
    extraction = store.get_extraction(job_id)
    result = load_extraction(extraction.payload, expected_sha256=extraction.payload_sha256)
    assert result.pages[0].decision == "OCR"
    assert result.pages[0].text == "OCR-ONLY"
    assert result.pages[0].engine == "fake"
    assert result.pages[0].engine_version == "test"
    assert len(result.pages[0].words) == 1
    word = result.pages[0].words[0]
    assert word.source.origin == "OCR"
    assert word.source.engine == "fake"
    assert word.source.engine_version == "test"
    assert word.bbox.units == "pixels"
    assert word.bbox.origin == "image"
    assert result.pages[1].decision == "NATIVE"
    assert result.pages[1].text == "native"
    assert "OCR-ONLY" not in result.pages[1].text
    # No page mixes native and OCR text.
    assert result.pages[0].text == "OCR-ONLY"


def test_no_engine_marks_failed_page_unusable_and_job_failed(tmp_path: Path) -> None:
    store, job_id, view = _ocr_job(tmp_path)
    out = run_ocr(store, job_id, engine=NullOcrEngine(), key="ocr-bad")
    assert not out.success
    assert out.failure is not None
    assert out.failure.reason_code == "NOT_INSTALLED"
    assert out.job.state is JobState.FAILED
    assert out.failure.install_hint
    with pytest.raises(ExtractionNotFound):
        store.get_extraction(job_id)
    rows = store._conn.execute(
        "SELECT page, decision, reason_code FROM job_pages WHERE job_id = ? ORDER BY page",
        (job_id,),
    ).fetchall()
    assert rows[0] == (1, "UNUSABLE", "NOT_INSTALLED")
    assert rows[1] == (2, "NATIVE", "pdfminer_text_layer")


def test_same_key_same_result_is_safe_and_changed_result_conflicts(tmp_path: Path) -> None:
    store, job_id, view = _ocr_job(tmp_path)
    engine = FakeOcrEngine({1: ocr_page(1, "OCR-ONLY", (72, 72, 300, 200))})
    first = run_ocr(store, job_id, engine=engine, key="ocr-same")
    assert first.success
    again = run_ocr(store, job_id, engine=engine, key="ocr-same")
    assert again.success
    assert again.result is not None
    assert again.result.pages[0].text == "OCR-ONLY"

    changed = FakeOcrEngine({1: ocr_page(1, "CHANGED", (72, 72, 300, 200))})
    with pytest.raises(IdempotencyConflict):
        run_ocr(store, job_id, engine=changed, key="ocr-same")
