"""T-012 consumption-gate tests: refused OCR-pending/FAILED jobs, accepted complete jobs."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from pypdf import PdfReader

from core.bank.consumption import BankConsumptionError, parse_job
from core.job_store import InputRecord, JobState, PageCommit, PayloadCommit
from core.ocr.models import NullOcrEngine
from core.ocr.pipeline import run_ocr
from core.pdf.payload import dump_extraction
from core.pdf.pipeline import extract_pages
from tests.support import ingest_fixtures as fx
from tests.support.ocr_fixtures import t009_extraction

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "eval" / "fixtures" / "synthetic_bank" / "layout_a_001.digital.pdf"


def _commit_result(
    tmp_path: Path,
    data: bytes,
    result: object,
) -> tuple[object, str]:
    store, _audit, _config = fx.workspace(tmp_path)
    job_id = fx.new_job(store)
    sha = hashlib.sha256(data).hexdigest()
    input_path = store.workspace / "jobs" / job_id / "input" / f"{sha}.pdf"
    input_path.parent.mkdir(parents=True, exist_ok=True)
    input_path.write_bytes(data)
    page_count = len(result.pages)  # type: ignore[attr-defined]
    store._write(
        job_id,
        "ingest",
        JobState.INGESTED,
        None,
        "worker",
        InputRecord(sha, len(data), page_count, "none"),
    )
    pages = tuple(
        PageCommit(
            page.page_number,
            page.decision,
            page.reason_code,
            page.page_width,
            page.page_height,
            page.rotation,
        )
        for page in result.pages  # type: ignore[attr-defined]
    )
    blob, payload_sha = dump_extraction(result)  # type: ignore[arg-type]
    store.commit_extraction(
        job_id,
        key="native",
        actor="worker",
        pages=pages,
        payload=PayloadCommit(sha, page_count, payload_sha, blob),
    )
    return store, job_id


def test_parse_job_refuses_ocr_pending_pages(tmp_path: Path) -> None:
    data = fx.pdf(2)
    sha = hashlib.sha256(data).hexdigest()
    result = t009_extraction(sha, 2, ocr_pages={1})
    store, job_id = _commit_result(tmp_path, data, result)

    with pytest.raises(BankConsumptionError) as excinfo:
        parse_job(store, job_id)

    assert excinfo.value.reason_code == "OCR_PENDING"


def test_parse_job_refuses_failed_jobs(tmp_path: Path) -> None:
    data = fx.pdf(2)
    sha = hashlib.sha256(data).hexdigest()
    result = t009_extraction(sha, 2, ocr_pages={1})
    store, job_id = _commit_result(tmp_path, data, result)

    failed = run_ocr(store, job_id, engine=NullOcrEngine(), key="ocr-failure")
    assert not failed.success
    assert failed.job.state is JobState.FAILED

    with pytest.raises(BankConsumptionError) as excinfo:
        parse_job(store, job_id)

    assert excinfo.value.reason_code == "JOB_NOT_EXTRACTED"


def test_parse_job_accepts_complete_native_extraction(tmp_path: Path) -> None:
    data = FIXTURE.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    page_count = len(PdfReader(str(FIXTURE)).pages)
    result = extract_pages(
        FIXTURE,
        input_sha256=sha,
        expected_page_count=page_count,
        input_size=len(data),
    )
    assert all(page.decision != "UNUSABLE" for page in result.pages)
    store, job_id = _commit_result(tmp_path, data, result)

    parsed = parse_job(store, job_id)

    assert parsed.status == "PARSED"
    assert len(parsed.rows) == 24
