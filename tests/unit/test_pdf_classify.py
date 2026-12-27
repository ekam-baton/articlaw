from __future__ import annotations

import pytest

from core.pdf.classify import classify_page
from tests.support.pdf_fixtures import make_page


@pytest.mark.parametrize(
    ("text", "word_count", "decision", "reason"),
    [
        ("Invoice No 12345 total 999.00", 5, "NATIVE", "native_text_layer"),
        ("", 0, "OCR", "no_text_layer"),
        ("   ", 0, "OCR", "no_text_layer"),
        ("Hello", 1, "OCR", "sparse_text_layer"),
        ("%%%% %%%% %%%% %%%% %%%% %%%%", 6, "OCR", "garbled_text_layer"),
    ],
)
def test_classify_page(
    text: str,
    word_count: int,
    decision: str,
    reason: str,
) -> None:
    page = make_page(
        words=word_count,
        text=text,
        page_width=595.0,
        page_height=842.0,
        word_box=(50_000.0, 50_000.0, 250_000.0, 150_000.0),
    )
    result = classify_page(page)
    assert result.decision == decision
    assert result.reason_code == reason


def test_sparse_hidden_text_on_scanned_looking_page_is_ocr_pending() -> None:
    # Five words, but each box is 1x1 point on a 595x842 page. The text is present and
    # the old whitespace ratio would not catch it; page coverage does.
    page = make_page(
        words=5,
        text="Invoice No 12345 total 999",
        page_width=595.0,
        page_height=842.0,
        word_box=(1_000.0, 1_000.0, 2_000.0, 2_000.0),
    )
    result = classify_page(page)
    assert result.decision == "OCR"
    assert result.reason_code == "low_text_coverage"


def test_rotated_page_uses_reported_page_dimensions_for_coverage() -> None:
    page = make_page(
        words=5,
        text="Invoice No 12345 total 999",
        page_width=842.0,
        page_height=595.0,
        rotation=90,
        word_box=(100_000.0, 100_000.0, 300_000.0, 200_000.0),
    )
    result = classify_page(page)
    assert result.decision == "NATIVE"
    assert result.reason_code == "native_text_layer"


def test_overlapping_word_boxes_do_not_double_count_coverage() -> None:
    # Sum of areas is 1601 points^2 (above the 1001.58 threshold), but the union is
    # only 801 points^2 plus one 1x1 point. The page must be OCR-pending, not NATIVE.
    page = make_page(
        words=3,
        text="Invoice No 12345",
        word_boxes=(
            (50_000.0, 50_000.0, 90_000.0, 70_000.0),
            (50_000.0, 50_000.0, 90_000.0, 70_000.0),
            (500_000.0, 700_000.0, 501_000.0, 701_000.0),
        ),
    )
    result = classify_page(page)
    assert result.decision == "OCR"
    assert result.reason_code == "low_text_coverage"
