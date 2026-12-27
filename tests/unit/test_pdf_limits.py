from __future__ import annotations

import pytest

from core.pdf.errors import OutputLimitExceeded
from core.pdf.limits import ExtractionLimits, validate_extraction_limits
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
