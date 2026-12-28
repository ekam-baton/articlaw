"""Job-level OCR orchestration for T-010.

Only pages whose T-009 decision is OCR are sent to the engine. OCR text replaces the
page text; native words for that page are discarded. Success updates the complete page
set and payload in one audited commit and leaves the job EXTRACTED. Any terminal engine
failure marks the failed page UNUSABLE and moves the job EXTRACTED -> FAILED.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path

from core.ingest.secret import PdfPassword
from core.job_store import JobReason, JobStore, JobView, PageCommit, PayloadCommit
from core.ocr.models import (
    OcrEngine,
    OcrFailure,
    OcrOptions,
    OcrPageRef,
    OcrPageResult,
)
from core.pdf.models import ExtractionResult, PageExtraction, SourceRef, Word
from core.pdf.payload import dump_extraction, load_extraction
from core.state_machine import IllegalTransition, JobState


@dataclass(frozen=True, slots=True)
class OcrRunResult:
    success: bool
    job: JobView
    result: ExtractionResult | None = None
    failure: OcrFailure | None = None
    committed: bool = False


def _input_path(store: JobStore, job_id: str, input_sha256: str) -> Path:
    return store.workspace / "jobs" / job_id / "input" / f"{input_sha256}.pdf"


def _ocr_page(page: PageExtraction, result: OcrPageResult, input_sha256: str) -> PageExtraction:
    words = tuple(
        Word(
            text=line.text,
            bbox=line.bbox,
            source=SourceRef(
                input_sha256=input_sha256,
                page=page.page_number,
                origin="OCR",
                engine=result.engine_id,
                engine_version=result.engine_version,
            ),
        )
        for line in result.lines
    )
    return PageExtraction(
        page_number=page.page_number,
        page_width=result.page_width,
        page_height=result.page_height,
        rotation=page.rotation,
        words=words,
        text=result.text,
        decision="OCR",
        reason_code="ocr_ok",
        engine=result.engine_id,
        engine_version=result.engine_version,
        page_units=result.page_units,
        image_area_ratio=page.image_area_ratio,
    )


def _page_commit(page: PageExtraction) -> PageCommit:
    return PageCommit(
        page.page_number,
        page.decision,
        page.reason_code,
        page.page_width,
        page.page_height,
        page.rotation,
    )


def _engine_failure(
    engine: OcrEngine, page: PageExtraction | None
) -> OcrFailure | None:
    availability = engine.availability()
    if availability == "INSTALLED":
        return None
    reason = {
        "NOT_INSTALLED": "NOT_INSTALLED",
        "MODEL_MISSING": "MODEL_MISSING",
        "UNSUPPORTED": "UNSUPPORTED",
    }.get(availability, "UNSUPPORTED")
    return OcrFailure(
        reason,
        page_number=page.page_number if page is not None else None,
        engine_id=engine.engine_id,
        install_hint=(
            "Install an optional OCR engine for this job; digital-only jobs do not need one."
            if availability == "NOT_INSTALLED"
            else "Install the OCR engine and its model, or use a digital-native job."
        ),
    )


def run_ocr(
    store: JobStore,
    job_id: str,
    *,
    engine: OcrEngine,
    key: str,
    actor: str = "worker",
    password: PdfPassword | None = None,
) -> OcrRunResult:
    """Resolve all OCR pages in an EXTRACTED job, or fail it with a typed terminal error."""
    view = store.get_input(job_id)
    job = store.get_job(job_id)
    if job.state is not JobState.EXTRACTED:
        raise IllegalTransition("OCR requires an EXTRACTED job")

    extraction = store.get_extraction(job_id)
    result = load_extraction(extraction.payload, expected_sha256=extraction.payload_sha256)
    if not any(page.decision == "OCR" for page in result.pages):
        return OcrRunResult(success=True, job=job, result=result, committed=False)

    preflight = _engine_failure(
        engine, next((page for page in result.pages if page.decision == "OCR"), None)
    )
    if preflight is not None:
        pages = list(result.pages)
        first_ocr = next(i for i, page in enumerate(result.pages) if page.decision == "OCR")
        pages[first_ocr] = replace(
            pages[first_ocr],
            decision="UNUSABLE",
            reason_code=preflight.reason_code,
        )
        _commit_failure(store, job_id, key, actor, pages, preflight)
        return OcrRunResult(
            success=False,
            job=store.get_job(job_id),
            failure=preflight,
            committed=True,
        )

    updated: list[PageExtraction] = list(result.pages)
    failed: OcrFailure | None = None
    failed_index: int | None = None
    for index, page in enumerate(result.pages):
        if page.decision != "OCR":
            continue
        ref = OcrPageRef(
            input_path=_input_path(store, job_id, view.input_sha256),
            input_sha256=view.input_sha256,
            page_number=page.page_number,
            page_count=view.page_count,
            page_width=page.page_width,
            page_height=page.page_height,
            page_units="pixels",
            page_origin="image",
        )
        try:
            password_text = password.reveal().decode("utf-8") if password else None
            ocr = engine.recognise(ref, OcrOptions(password=password_text))
        except OcrFailure as exc:
            failed = exc
            failed_index = index
            break
        updated[index] = _ocr_page(page, ocr, view.input_sha256)

    if failed is not None:
        if failed_index is None:
            raise RuntimeError("OCR failure without a page index")
        pages = list(updated)
        pages[failed_index] = replace(
            pages[failed_index],
            decision="UNUSABLE",
            reason_code=failed.reason_code,
        )
        _commit_failure(store, job_id, key, actor, pages, failed)
        return OcrRunResult(
            success=False,
            job=store.get_job(job_id),
            failure=failed,
            committed=True,
        )

    new_result = replace(result, pages=tuple(updated))
    blob, payload_sha256 = dump_extraction(new_result)
    payload = PayloadCommit(view.input_sha256, new_result.page_count, payload_sha256, blob)
    page_commits = tuple(_page_commit(page) for page in new_result.pages)
    store.commit_ocr_result(
        job_id,
        key=key,
        actor=actor,
        pages=page_commits,
        payload=payload,
    )
    return OcrRunResult(
        success=True,
        job=store.get_job(job_id),
        result=new_result,
        committed=True,
    )


def _commit_failure(
    store: JobStore,
    job_id: str,
    key: str,
    actor: str,
    pages: list[PageExtraction],
    failure: OcrFailure,
) -> None:
    reason = (
        JobReason.WORKER_INTERRUPTED
        if failure.reason_code in {"TIMEOUT", "CRASH"}
        else JobReason.STAGE_ERROR
    )
    page_commits = tuple(_page_commit(page) for page in pages)
    store.commit_ocr_result(
        job_id,
        key=key,
        actor=actor,
        pages=page_commits,
        reason=reason,
    )