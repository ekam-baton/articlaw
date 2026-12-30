"""Regression test: an OCR failure must not make retry return to EXTRACTED.

The extraction stage marker can be committed before the OCR attempt. If OCR then
fails, the job is FAILED with ``failed_from=EXTRACTED`` but no payload. Retrying
must send it back to INGESTED so extraction can be re-run, not to EXTRACTED
without a payload.

The test uses synthetic PDFs only and never logs document text.
"""

from __future__ import annotations

import hashlib
import io

import pytest

from core.dummy_pipeline import run_pipeline
from core.job_store import InputRecord, JobReason, PageCommit, PayloadCommit, Stage
from core.pdf.models import ExtractionResult, PageExtraction
from core.pdf.payload import dump_extraction
from core.state_machine import JobState
from tests.support import ingest_fixtures as fx

S = JobState


def _pages(page_count: int = 1) -> tuple[PageCommit, ...]:
    return tuple(
        PageCommit(page, "NATIVE", "pdfminer_text_layer", 612.0, 792.0, 0)
        for page in range(1, page_count + 1)
    )


def _unusable(page_count: int = 1) -> tuple[PageCommit, ...]:
    return tuple(
        PageCommit(page, "UNUSABLE", "ocr_unavailable", 1.0, 1.0, 0)
        for page in range(1, page_count + 1)
    )


def _synthetic_pdf() -> bytes:
    canvas_cls = pytest.importorskip("reportlab.pdfgen.canvas").Canvas
    buf = io.BytesIO()
    pdf = canvas_cls(buf, pagesize=(612.0, 792.0))
    pdf.setFont("Helvetica", 12)
    pdf.drawString(72, 720, "SYNTHETIC TEST PAGE")
    pdf.showPage()
    pdf.save()
    return buf.getvalue()


def _result(input_record: InputRecord, page_count: int = 1) -> ExtractionResult:
    return ExtractionResult(
        input_record.input_sha256,
        page_count,
        "pdfminer.six",
        "20260107",
        tuple(
            PageExtraction(
                page,
                612.0,
                792.0,
                0,
                (),
                "synthetic",
                "NATIVE",
                "pdfminer_text_layer",
                "pdfminer.six",
                "20260107",
            )
            for page in range(1, page_count + 1)
        ),
    )


def _payload(input_record: InputRecord, result: ExtractionResult) -> PayloadCommit:
    blob, payload_sha256 = dump_extraction(result)
    return PayloadCommit(input_record.input_sha256, result.page_count, payload_sha256, blob)


def test_ocr_failure_retry_does_not_return_to_extraction_without_payload(
    tmp_path,
) -> None:
    store, _audit, _config = fx.workspace(tmp_path)
    job_id = fx.new_job(store)
    data = _synthetic_pdf()
    input_sha256 = hashlib.sha256(data).hexdigest()
    input_dir = store.workspace / "jobs" / job_id / "input"
    input_dir.mkdir(parents=True, exist_ok=True)
    (input_dir / f"{input_sha256}.pdf").write_bytes(data)
    record = InputRecord(input_sha256, len(data), 1, "none")
    store.ingest_job(job_id, record, key="ingest-1", actor="owner")

    # The EXTRACT stage marker is committed, then OCR fails before any payload.
    store.advance_stage(job_id, Stage.EXTRACT, key="extract-start", actor="worker")
    store.commit_extraction(
        job_id,
        key="ocr-failure",
        actor="worker",
        pages=_unusable(1),
        payload=None,
        reason=JobReason.STAGE_ERROR,
    )
    assert store.get_job(job_id).state is S.FAILED

    retried = store.retry_job(job_id, key="ocr-retry", actor="worker")
    assert retried.state is S.INGESTED, "retry must not re-enter EXTRACTED without a payload"

    # Succeed: commit a real extraction, then run the pipeline to review.
    result = _result(record, page_count=1)
    store.commit_extraction(
        job_id,
        key="ocr-success",
        actor="worker",
        pages=_pages(1),
        payload=_payload(record, result),
    )
    final = run_pipeline(store, job_id)
    assert final.state is S.NEEDS_REVIEW

    extraction = store.get_extraction(job_id)
    assert extraction.payload
    assert len(extraction.pages) == 1
    store.close()
