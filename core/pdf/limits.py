"""Provisional T-009 output limits and fail-closed validation."""

from __future__ import annotations

from dataclasses import dataclass

from core.pdf.errors import OutputLimitExceeded
from core.pdf.models import ExtractionResult, PageExtraction
from core.pdf.payload import canonical_json_bytes


@dataclass(frozen=True, slots=True)
class ExtractionLimits:
    """Provisional limits. Measure before fixing any of these in the design."""

    input_bytes_max: int = 262_144_000  # T-008 hard ceiling: 250 MiB
    page_count_max: int = 1_000  # T-008 hard ceiling
    per_page_payload_bytes_max: int = 4 * 1024 * 1024
    words_per_page_max: int = 200_000
    total_words_max: int = 2_000_000
    total_chars_max: int = 40_000_000
    total_payload_bytes_max: int = 128 * 1024 * 1024
    # Classifier routing thresholds. Exact-boundary semantics: a value equal to a
    # maximum/minimum is not below/above it, so it takes the non-OCR branch unless
    # another condition applies.
    min_page_coverage: float = 0.002
    min_words: int = 3
    max_symbol_ratio: float = 0.20
    min_image_area_ratio: float = 0.50
    max_image_text_coverage: float = 0.05


def _check_limit(name: str, actual: int, maximum: int) -> None:
    if actual > maximum:
        raise OutputLimitExceeded(name, actual, maximum)


def validate_extraction_budget(
    input_size: int,
    expected_page_count: int,
    limits: ExtractionLimits | None = None,
) -> None:
    """Check input size and the expected page count before any parsing.

    The page count is advisory until the parser reports pages, but it is still capped
    before parsing so a mislabelled job cannot ask the parser to iterate an unbounded
    page count. This bounds counters, not parser memory or CPU. The T-009 supervisor runs
    this in a separate worker process and kills it on a wall-clock deadline; that bounds
    CPU/wall time only, not parser memory or network use, so this is not a sandbox.
    """
    if limits is None:
        limits = ExtractionLimits()
    if input_size <= 0:
        raise OutputLimitExceeded("input_size", input_size, 1)
    _check_limit("input_bytes", input_size, limits.input_bytes_max)
    if expected_page_count <= 0:
        raise OutputLimitExceeded("expected_page_count", expected_page_count, 1)
    _check_limit("expected_page_count", expected_page_count, limits.page_count_max)


def enforce_page_budget(
    page: PageExtraction,
    totals: tuple[int, int, int],
    limits: ExtractionLimits,
) -> tuple[int, int, int]:
    """Check one page and cumulative counters; return updated totals.

    Called once per parsed page so page/output caps fail before the next page is
    parsed. The totals are (words, chars, per-page payload bytes summed).
    """
    total_words, total_chars, total_payload_bytes = totals
    _check_limit("words_per_page", len(page.words), limits.words_per_page_max)
    page_bytes = len(canonical_json_bytes(page.to_dict()))
    _check_limit("per_page_payload_bytes", page_bytes, limits.per_page_payload_bytes_max)
    total_words += len(page.words)
    total_chars += len(page.text)
    total_payload_bytes += page_bytes
    _check_limit("total_words", total_words, limits.total_words_max)
    _check_limit("total_chars", total_chars, limits.total_chars_max)
    _check_limit("total_payload_bytes", total_payload_bytes, limits.total_payload_bytes_max)
    return total_words, total_chars, total_payload_bytes


def validate_extraction_limits(
    result: ExtractionResult,
    input_size: int,
    limits: ExtractionLimits | None = None,
) -> None:
    """Validate a completed extraction against provisional limits.

    This is fail-closed: an oversized result raises ``OutputLimitExceeded`` and is never
    published or handed to T-012. The limits are candidates until measured. The
    extractor also enforces the same caps per page while parsing; this final check
    catches any completed result that bypassed that path.
    """
    if limits is None:
        limits = ExtractionLimits()
    validate_extraction_budget(input_size, result.page_count, limits)

    totals = (0, 0, 0)
    for page in result.pages:
        totals = enforce_page_budget(page, totals, limits)

    payload_bytes = len(canonical_json_bytes(result.to_dict()))
    _check_limit("total_payload_bytes", payload_bytes, limits.total_payload_bytes_max)
