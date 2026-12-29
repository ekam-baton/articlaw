"""T-010 job-level tests: OCR-only routing, atomic success/failure, retry/conflict."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from core.job_store import (
    ExtractionNotFound,
    InputRecord,
    JobStore,
    PageCommit,
    PayloadCommit,
)
from core.ocr.models import (
    FakeOcrEngine,
    NullOcrEngine,
    OcrFailure,
    OcrOptions,
    OcrPageRef,
    OcrPageResult,
)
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


def _ocr_page(page_number: int, text: str) -> object:
    return ocr_page(
        page_number,
        text,
        (72, 72, 300, 200),
        page_units="points",
        page_origin="pdf",
    )


def test_ocr_only_replaces_page_and_leaves_native_untouched(tmp_path: Path) -> None:
    store, job_id, view = _ocr_job(tmp_path)
    engine = FakeOcrEngine({1: _ocr_page(1, "OCR-ONLY")})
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
    assert word.bbox.units == "points"
    assert word.bbox.origin == "pdf"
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


class _SuccessThenFailEngine:
    """Trigger a successful run, then fail the current run with a stale payload."""

    engine_id = "trigger"
    engine_version = "test"

    def __init__(self, store: JobStore, job_id: str, success_text: str) -> None:
        self.store = store
        self.job_id = job_id
        self.success_text = success_text
        self.success_done = False
        self.calls = 0

    def availability(self) -> str:
        return "INSTALLED"

    def recognise(self, page: OcrPageRef, options: OcrOptions) -> OcrPageResult:
        self.calls += 1
        if not self.success_done:
            self.success_done = True
            success_engine = FakeOcrEngine(
                {page.page_number: _ocr_page(page.page_number, self.success_text)}
            )
            out = run_ocr(
                self.store,
                self.job_id,
                engine=success_engine,
                key="ocr-concurrent-success",
            )
            assert out.success, out.failure
        raise OcrFailure("CRASH", page_number=page.page_number, engine_id="trigger")


class _AvailabilityThenSuccessEngine:
    """Trigger a successful run from preflight, then report the engine as missing."""

    engine_id = "trigger"
    engine_version = "test"

    def __init__(self, store: JobStore, job_id: str, success_text: str) -> None:
        self.store = store
        self.job_id = job_id
        self.success_text = success_text
        self.success_done = False

    def availability(self) -> str:
        if not self.success_done:
            self.success_done = True
            success_engine = FakeOcrEngine({1: _ocr_page(1, self.success_text)})
            out = run_ocr(
                self.store,
                self.job_id,
                engine=success_engine,
                key="ocr-preflight-success",
            )
            assert out.success, out.failure
        return "NOT_INSTALLED"

    def recognise(self, page: OcrPageRef, options: OcrOptions) -> OcrPageResult:
        raise AssertionError("the preflight failure must not call the engine")


def test_run_ocr_concurrent_success_before_failure_returns_concurrent_commit(
    tmp_path: Path,
) -> None:
    store, job_id, _view = _ocr_job(tmp_path)
    old = store.get_extraction(job_id).payload_sha256
    before_transitions = len(store.transitions(job_id))
    engine = _SuccessThenFailEngine(store, job_id, "SUCCESS-BEFORE-FAIL")

    out = run_ocr(store, job_id, engine=engine, key="ocr-concurrent-fail")

    assert not out.success
    assert out.failure is not None
    assert out.failure.reason_code == "CONCURRENT_COMMIT"
    assert out.committed is False
    assert out.job.state is JobState.EXTRACTED
    current = store.get_extraction(job_id)
    assert current.payload_sha256 != old
    result = load_extraction(current.payload, expected_sha256=current.payload_sha256)
    assert result.pages[0].text == "SUCCESS-BEFORE-FAIL"
    assert store.get_ocr_failure(job_id) is None
    assert len(store.transitions(job_id)) == before_transitions + 1


def test_run_ocr_after_failed_job_returns_typed_result(tmp_path: Path) -> None:
    store, job_id, _view = _ocr_job(tmp_path)
    first = run_ocr(store, job_id, engine=NullOcrEngine(), key="ocr-first-failure")
    assert not first.success
    assert first.job.state is JobState.FAILED
    first_failure = store.get_ocr_failure(job_id)
    assert first_failure is not None
    before_transitions = len(store.transitions(job_id))

    second = run_ocr(
        store,
        job_id,
        engine=FakeOcrEngine({1: _ocr_page(1, "LATE")}),
        key="ocr-after-failure",
    )

    assert not second.success
    assert second.failure is not None
    assert second.failure.reason_code == "EXTRACTION_NOT_FOUND"
    assert second.committed is False
    assert second.result is None
    assert second.job.state is JobState.FAILED
    assert len(store.transitions(job_id)) == before_transitions
    assert store.get_ocr_failure(job_id) == first_failure


def test_run_ocr_concurrent_success_before_preflight_failure_returns_concurrent_commit(
    tmp_path: Path,
) -> None:
    store, job_id, _view = _ocr_job(tmp_path)
    old = store.get_extraction(job_id).payload_sha256
    before_transitions = len(store.transitions(job_id))
    engine = _AvailabilityThenSuccessEngine(store, job_id, "PREFLIGHT-SUCCESS")

    out = run_ocr(store, job_id, engine=engine, key="ocr-preflight-concurrent-fail")

    assert not out.success
    assert out.failure is not None
    assert out.failure.reason_code == "CONCURRENT_COMMIT"
    assert out.committed is False
    assert out.job.state is JobState.EXTRACTED
    current = store.get_extraction(job_id)
    assert current.payload_sha256 != old
    result = load_extraction(current.payload, expected_sha256=current.payload_sha256)
    assert result.pages[0].text == "PREFLIGHT-SUCCESS"
    assert store.get_ocr_failure(job_id) is None
    assert len(store.transitions(job_id)) == before_transitions + 1


def test_same_key_same_result_is_safe(tmp_path: Path) -> None:
    store, job_id, view = _ocr_job(tmp_path)
    engine = FakeOcrEngine({1: _ocr_page(1, "OCR-ONLY")})
    first = run_ocr(store, job_id, engine=engine, key="ocr-same")
    assert first.success
    again = run_ocr(store, job_id, engine=engine, key="ocr-same")
    assert again.success
    assert again.result is not None
    assert again.result.pages[0].text == "OCR-ONLY"
