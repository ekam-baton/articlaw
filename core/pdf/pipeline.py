"""T-009 extraction pipeline: extract, classify, validate, and fail closed."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from core.pdf.classify import classify_page
from core.pdf.errors import PageCountMismatch
from core.pdf.extract import PdfExtractor, PdfminerExtractor
from core.pdf.limits import ExtractionLimits, validate_extraction_budget, validate_extraction_limits
from core.pdf.models import ExtractionResult


def extract_pages(
    pdf_path: Path,
    *,
    input_sha256: str,
    expected_page_count: int,
    input_size: int,
    limits: ExtractionLimits | None = None,
    extractor: PdfExtractor | None = None,
    password: str | None = None,
) -> ExtractionResult:
    """Extract a PDF, classify every page, and apply provisional limits.

    The result is classified, not trusted: a page with no usable text layer is OCR-pending,
    not silently treated as text. Input size and expected page count are checked before
    parsing, and per-page/cumulative output caps are enforced as pages are produced. These
    counters do not bound parser memory or CPU. The T-009 supervisor runs this in a
    separate worker process and kills it on a wall-clock deadline; that gives crash
    isolation and a timeout boundary, not a memory or network sandbox. Any limit
    violation raises ``OutputLimitExceeded``.
    """
    if limits is None:
        limits = ExtractionLimits()
    validate_extraction_budget(input_size, expected_page_count, limits)
    chosen = extractor or PdfminerExtractor()
    result = chosen.extract(
        pdf_path,
        input_sha256=input_sha256,
        expected_page_count=expected_page_count,
        input_size=input_size,
        limits=limits,
        password=password,
    )
    if result.page_count != expected_page_count:
        raise PageCountMismatch(
            f"extraction page count {result.page_count} does not match {expected_page_count}"
        )
    pages = []
    for page in result.pages:
        decision = classify_page(page, limits)
        pages.append(
            replace(
                page,
                decision=decision.decision,
                reason_code=decision.reason_code,
            )
        )
    result = replace(result, pages=tuple(pages))
    validate_extraction_limits(result, input_size, limits)
    return result
