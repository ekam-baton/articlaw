from __future__ import annotations

import pytest

from core.pdf.errors import OutputLimitExceeded
from core.pdf.limits import (
    ExtractionLimits,
    enforce_page_budget,
    validate_extraction_budget,
    validate_extraction_limits,
)
from tests.support.pdf_fixtures import make_page, make_result


def test_default_limits_accept_a_small_result() -> None:
    validate_extraction_limits(make_result(make_page()), input_size=1_000)


def test_input_size_limit_is_fail_closed() -> None:
    with pytest.raises(OutputLimitExceeded, match="input_bytes"):
        validate_extraction_limits(
            make_result(make_page()),
            input_size=11,
            limits=ExtractionLimits(input_bytes_max=10),
        )


def test_page_count_limit_is_fail_closed() -> None:
    with pytest.raises(OutputLimitExceeded, match="page_count"):
        validate_extraction_limits(
            make_result(make_page(1), make_page(2)),
            input_size=1_000,
            limits=ExtractionLimits(page_count_max=1),
        )


def test_words_per_page_limit_is_fail_closed() -> None:
    with pytest.raises(OutputLimitExceeded, match="words_per_page"):
        validate_extraction_limits(
            make_result(make_page(words=2)),
            input_size=1_000,
            limits=ExtractionLimits(words_per_page_max=1),
        )


def test_per_page_payload_limit_is_fail_closed() -> None:
    with pytest.raises(OutputLimitExceeded, match="per_page_payload_bytes"):
        validate_extraction_limits(
            make_result(make_page(words=20)),
            input_size=1_000,
            limits=ExtractionLimits(per_page_payload_bytes_max=100),
        )


def test_total_payload_limit_is_fail_closed() -> None:
    with pytest.raises(OutputLimitExceeded, match="total_payload_bytes"):
        validate_extraction_limits(
            make_result(make_page(words=2)),
            input_size=1_000,
            limits=ExtractionLimits(total_payload_bytes_max=10),
        )


def test_extraction_budget_rejects_oversized_input() -> None:
    with pytest.raises(OutputLimitExceeded, match="input_bytes"):
        validate_extraction_budget(11, 1, ExtractionLimits(input_bytes_max=10))


def test_extraction_budget_rejects_non_positive_expected_page_count() -> None:
    with pytest.raises(OutputLimitExceeded, match="expected_page_count"):
        validate_extraction_budget(1_000, 0, ExtractionLimits())


def test_extraction_budget_rejects_expected_page_count_over_cap() -> None:
    with pytest.raises(OutputLimitExceeded, match="expected_page_count"):
        validate_extraction_budget(1_000, 11, ExtractionLimits(page_count_max=10))


def test_enforce_page_budget_checks_cumulative_words_incrementally() -> None:
    page = make_page(words=2)
    limits = ExtractionLimits(total_words_max=2_000_000)
    totals = enforce_page_budget(page, (1_999_998, 0, 0), limits)
    assert totals[0] == 2_000_000
    with pytest.raises(OutputLimitExceeded, match="total_words"):
        enforce_page_budget(page, (1_999_999, 0, 0), limits)
