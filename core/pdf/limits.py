"""Provisional T-009 output limits and fail-closed validation."""

from __future__ import annotations

from dataclasses import dataclass

from core.pdf.errors import OutputLimitExceeded
from core.pdf.models import ExtractionResult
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


def _check_limit(name: str, actual: int, maximum: int) -> None:
    if actual > maximum:
        raise OutputLimitExceeded(name, actual, maximum)


def validate_extraction_limits(
    result: ExtractionResult,
    input_size: int,
    limits: ExtractionLimits | None = None,
) -> None:
    """Validate a completed extraction against provisional limits.

    This is fail-closed: an oversized result raises ``OutputLimitExceeded`` and is never
    published or handed to T-012. The limits are candidates until measured.
    """
    if limits is None:
        limits = ExtractionLimits()
    if input_size <= 0:
        raise OutputLimitExceeded("input_size", input_size, 1)
    _check_limit("input_bytes", input_size, limits.input_bytes_max)
    _check_limit("page_count", result.page_count, limits.page_count_max)

    total_words = 0
    total_chars = 0
    for page in result.pages:
        page_words = len(page.words)
        _check_limit("words_per_page", page_words, limits.words_per_page_max)
        total_words += page_words
        total_chars += len(page.text)
        page_bytes = len(canonical_json_bytes(page.to_dict()))
        _check_limit("per_page_payload_bytes", page_bytes, limits.per_page_payload_bytes_max)

    _check_limit("total_words", total_words, limits.total_words_max)
    _check_limit("total_chars", total_chars, limits.total_chars_max)
    payload_bytes = len(canonical_json_bytes(result.to_dict()))
    _check_limit("total_payload_bytes", payload_bytes, limits.total_payload_bytes_max)
