"""Job-level OCR orchestration for T-010.

Only pages whose T-009 decision is OCR and whose reason is not already resolved are sent to
the engine. OCR text replaces the page text; native words for that page are discarded. A
success updates the complete page set and payload in one audited commit and leaves the job
EXTRACTED. Any terminal engine failure marks the failed page UNUSABLE and moves the job
EXTRACTED -> FAILED. Resolved pages are never requeued.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from pathlib import Path

from core.ingest.secret import PdfPassword
from core.job_store import (
    ConcurrentModification,
    JobReason,
    JobStore,
    JobView,
    OcrFailureRecord,
    PageCommit,
    PayloadCommit,
)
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


# Engine-supplied failure codes are accepted only from this closed set. Any other code is
# normalized to ENGINE_ERROR so a future engine cannot introduce uncontrolled reasons.
ENGINE_FAILURE_REASON_CODES = frozenset(
    {
        "ENGINE_MISSING",
        "NOT_INSTALLED",
        "MODEL_MISSING",
        "UNSUPPORTED",
        "TIMEOUT",
        "CRASH",
        "ENGINE_ERROR",
        "MALFORMED",
        "EMPTY",
        "PAGE_MISMATCH",
        "OUT_OF_PAGE_BOX",
        "BOX_INVALID",
        "PAGE_NOT_FOUND",
        "OUTPUT_LIMIT",
    }
)


def _input_path(store: JobStore, job_id: str, input_sha256: str) -> Path:
    return store.workspace / "jobs" / job_id / "input" / f"{input_sha256}.pdf"


def _validate_ocr_result(
    page: PageExtraction,
    result: OcrPageResult,
    engine_id: str,
    engine_version: str,
) -> None:
    """Reject engine identity/geometry/box mistakes before they become accepted text."""
    if result.page_number != page.page_number:
        raise OcrFailure(
            "PAGE_MISMATCH",
            page_number=page.page_number,
            engine_id=engine_id,
            detail=(
                f"The engine returned page {result.page_number} for input page {page.page_number}."
            ),
        )
    if result.engine_id != engine_id or result.engine_version != engine_version:
        raise OcrFailure(
            "MALFORMED",
            page_number=page.page_number,
            engine_id=engine_id,
            detail="The engine returned a different engine identity.",
        )
    if (
        not math.isclose(result.page_width, page.page_width, rel_tol=0.0, abs_tol=1e-9)
        or not math.isclose(result.page_height, page.page_height, rel_tol=0.0, abs_tol=1e-9)
        or result.page_units != page.page_units
        or result.page_origin != ("pdf" if page.page_units == "points" else "image")
    ):
        raise OcrFailure(
            "PAGE_MISMATCH",
            page_number=page.page_number,
            engine_id=engine_id,
            detail="The engine returned page geometry that does not match the input page.",
        )
    if not result.text.strip() or not result.lines:
        raise OcrFailure(
            "EMPTY",
            page_number=page.page_number,
            engine_id=engine_id,
            detail="The OCR engine returned an empty page result.",
        )
    tolerance = 1e-6 * max(1.0, page.page_width, page.page_height)
    for line in result.lines:
        if line.bbox.units != result.page_units or line.bbox.origin != result.page_origin:
            raise OcrFailure(
                "OUT_OF_PAGE_BOX",
                page_number=page.page_number,
                engine_id=engine_id,
                detail="An OCR line box does not use the page units/origin.",
            )
        x0, y0, x1, y1 = line.bbox.to_float()
        if (
            x0 < -tolerance
            or y0 < -tolerance
            or x1 > page.page_width + tolerance
            or y1 > page.page_height + tolerance
        ):
            raise OcrFailure(
                "OUT_OF_PAGE_BOX",
                page_number=page.page_number,
                engine_id=engine_id,
                detail="An OCR line box is outside the page.",
            )


def _sanitize_engine_failure(exc: OcrFailure, page_number: int, engine_id: str) -> OcrFailure:
    """Keep an allowlisted typed code, drop engine-supplied text that may leak data."""
    reason_code = (
        exc.reason_code if exc.reason_code in ENGINE_FAILURE_REASON_CODES else "ENGINE_ERROR"
    )
    hint = {
        "ENGINE_MISSING": (
            "The OCR engine command could not be found. Install the engine and retry."
        ),
        "NOT_INSTALLED": (
            "Install an optional OCR engine for this job; digital-only jobs do not need one."
        ),
        "MODEL_MISSING": "Install the OCR engine and its model, or use a digital-native job.",
        "UNSUPPORTED": "This job's page type is not supported by the OCR engine.",
        "TIMEOUT": "The OCR engine exceeded its time limit.",
        "CRASH": "The OCR engine exited without a valid result.",
    }.get(reason_code)
    return OcrFailure(
        reason_code,
        page_number=page_number,
        engine_id=engine_id,
        install_hint=hint,
        detail="The OCR engine failed.",
    )


def _ocr_page(
    page: PageExtraction,
    result: OcrPageResult,
    input_sha256: str,
    engine_id: str,
    engine_version: str,
) -> PageExtraction:
    _validate_ocr_result(page, result, engine_id, engine_version)
    words = tuple(
        Word(
            text=line.text,
            bbox=line.bbox,
            confidence=line.confidence,
            source=SourceRef(
                input_sha256=input_sha256,
                page=page.page_number,
                origin="OCR",
                engine=engine_id,
                engine_version=engine_version,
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
        engine=engine_id,
        engine_version=engine_version,
        page_units=result.page_units,
        image_area_ratio=page.image_area_ratio,
        dpi=result.dpi,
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
    engine: OcrEngine, page: PageExtraction | None, availability: str
) -> OcrFailure | None:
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
    """Resolve pending OCR pages in an EXTRACTED job, or fail it with a typed terminal error."""
    view = store.get_input(job_id)
    job = store.get_job(job_id)
    if job.state is not JobState.EXTRACTED:
        if job.state is JobState.FAILED:
            return OcrRunResult(
                success=False,
                job=job,
                failure=OcrFailure(
                    "EXTRACTION_NOT_FOUND",
                    detail=("The job has already failed and has no extraction payload to retry."),
                ),
                committed=False,
            )
        raise IllegalTransition("OCR requires an EXTRACTED job")

    extraction = store.get_extraction(job_id)
    result = load_extraction(extraction.payload, expected_sha256=extraction.payload_sha256)
    pending = [
        index
        for index, page in enumerate(result.pages)
        if page.decision == "OCR" and page.reason_code != "ocr_ok"
    ]
    if not pending:
        return OcrRunResult(success=True, job=job, result=result, committed=False)

    try:
        availability = engine.availability()
    except Exception:
        # The failure record has a closed availability set; an unavailable check is
        # reported as UNSUPPORTED while the failure reason stays ENGINE_ERROR.
        availability = "UNSUPPORTED"
        broken = OcrFailure(
            "ENGINE_ERROR",
            engine_id=getattr(engine, "engine_id", None),
            detail="The OCR engine availability check failed.",
        )
        return _run_preflight_failure(
            store,
            job_id,
            key,
            actor,
            result,
            pending,
            broken,
            availability,
            extraction.payload_sha256,
        )
    preflight = _engine_failure(engine, result.pages[pending[0]], availability)
    if preflight is not None:
        return _run_preflight_failure(
            store,
            job_id,
            key,
            actor,
            result,
            pending,
            preflight,
            availability,
            extraction.payload_sha256,
        )

    updated: list[PageExtraction] = list(result.pages)
    failed: OcrFailure | None = None
    failed_index: int | None = None
    for index in pending:
        page = result.pages[index]
        ref = OcrPageRef(
            input_path=_input_path(store, job_id, view.input_sha256),
            input_sha256=view.input_sha256,
            page_number=page.page_number,
            page_count=view.page_count,
            page_width=page.page_width,
            page_height=page.page_height,
            page_units=page.page_units,
            page_origin=("pdf" if page.page_units == "points" else "image"),
        )
        try:
            password_text = password.reveal().decode("utf-8") if password else None
            ocr = engine.recognise(ref, OcrOptions(password=password_text))
            updated[index] = _ocr_page(
                page,
                ocr,
                view.input_sha256,
                engine.engine_id,
                engine.engine_version,
            )
        except OcrFailure as exc:
            failed = _sanitize_engine_failure(exc, page.page_number, engine.engine_id)
            failed_index = index
            break
        except Exception:
            # Do not let an engine exception escape: it may contain document text or the
            # password, and the page/job must still fail with a typed, non-leaking error.
            failed = OcrFailure(
                "ENGINE_ERROR",
                page_number=page.page_number,
                engine_id=engine.engine_id,
                detail="The OCR engine failed.",
            )
            failed_index = index
            break

    if failed is not None:
        if failed_index is None:
            raise RuntimeError("OCR failure without a page index")
        pages = list(updated)
        pages[failed_index] = replace(
            pages[failed_index],
            decision="UNUSABLE",
            reason_code=failed.reason_code,
        )
        committed = _commit_failure(
            store,
            job_id,
            key,
            actor,
            pages,
            failed,
            availability,
            extraction.payload_sha256,
        )
        if not committed:
            return OcrRunResult(
                success=False,
                job=store.get_job(job_id),
                failure=OcrFailure(
                    "CONCURRENT_COMMIT",
                    detail="The extraction changed while OCR was running; retry.",
                ),
                committed=False,
            )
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
    try:
        store.commit_ocr_result(
            job_id,
            key=key,
            actor=actor,
            pages=page_commits,
            payload=payload,
            expected_payload_sha256=extraction.payload_sha256,
        )
    except ConcurrentModification:
        return OcrRunResult(
            success=False,
            job=store.get_job(job_id),
            failure=OcrFailure(
                "CONCURRENT_COMMIT",
                detail="The extraction changed while OCR was running; retry.",
            ),
            committed=False,
        )
    return OcrRunResult(
        success=True,
        job=store.get_job(job_id),
        result=new_result,
        committed=True,
    )


def _run_preflight_failure(
    store: JobStore,
    job_id: str,
    key: str,
    actor: str,
    result: ExtractionResult,
    pending: list[int],
    failure: OcrFailure,
    availability: str,
    expected_payload_sha256: str,
) -> OcrRunResult:
    pages = list(result.pages)
    for index in pending:
        pages[index] = replace(
            pages[index],
            decision="UNUSABLE",
            reason_code=failure.reason_code,
        )
    committed = _commit_failure(
        store,
        job_id,
        key,
        actor,
        pages,
        failure,
        availability,
        expected_payload_sha256,
    )
    if not committed:
        return OcrRunResult(
            success=False,
            job=store.get_job(job_id),
            failure=OcrFailure(
                "CONCURRENT_COMMIT",
                detail="The extraction changed while OCR was running; retry.",
            ),
            committed=False,
        )
    return OcrRunResult(
        success=False,
        job=store.get_job(job_id),
        failure=failure,
        committed=True,
    )


def _commit_failure(
    store: JobStore,
    job_id: str,
    key: str,
    actor: str,
    pages: list[PageExtraction],
    failure: OcrFailure,
    availability: str,
    expected_payload_sha256: str,
) -> bool:
    reason = (
        JobReason.WORKER_INTERRUPTED
        if failure.reason_code in {"TIMEOUT", "CRASH"}
        else JobReason.STAGE_ERROR
    )
    page_commits = tuple(_page_commit(page) for page in pages)
    record = OcrFailureRecord(
        job_id=job_id,
        payload_sha256=expected_payload_sha256,
        page_number=failure.page_number,
        reason_code=failure.reason_code,
        engine_id=failure.engine_id,
        install_hint=failure.install_hint,
        availability=availability,
        created_at=store._now(),
    )
    try:
        store.commit_ocr_result(
            job_id,
            key=key,
            actor=actor,
            pages=page_commits,
            reason=reason,
            ocr_failure=record,
            expected_payload_sha256=expected_payload_sha256,
        )
    except ConcurrentModification:
        return False
    return True
