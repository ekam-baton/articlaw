from __future__ import annotations

import pytest

from core.pdf.classify import classify_page
from core.pdf.limits import ExtractionLimits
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


def test_cid_replacement_and_private_use_route_to_ocr() -> None:
    cases = [
        ("(cid:123) invoice number total amount", "cid_text_layer"),
        ("\ufffd invoice number total amount", "replacement_character"),
        ("\ue000 invoice number total amount", "private_use_character"),
    ]
    full_box = (0.0, 0.0, 595_000.0, 842_000.0)
    for text, reason in cases:
        page = make_page(
            words=5,
            text=text,
            word_boxes=(full_box,) * 5,
        )
        result = classify_page(page)
        assert result.decision == "OCR"
        assert result.reason_code == reason


def test_mostly_image_with_footer_routes_to_ocr() -> None:
    page = make_page(
        words=8,
        text="Footer account statement end of scan page one",
        page_width=1000.0,
        page_height=1000.0,
        word_boxes=tuple((50.0 * i, 0.0, 50.0 * (i + 1), 25_000.0) for i in range(8)),
        image_area_ratio=1.0,
    )
    result = classify_page(page)
    assert result.decision == "OCR"
    assert result.reason_code == "mostly_image_little_text"


def test_classifier_thresholds_exact_boundaries() -> None:
    limits = ExtractionLimits(
        min_page_coverage=0.002,
        min_words=1,
        max_symbol_ratio=0.20,
        min_image_area_ratio=0.50,
        max_image_text_coverage=0.05,
    )
    # Coverage exactly at the minimum: not below it, so NATIVE.
    exact_coverage = make_page(
        words=1,
        text="word",
        page_width=1000.0,
        page_height=1000.0,
        word_boxes=((0.0, 0.0, 20_000.0, 100_000.0),),
    )
    assert classify_page(exact_coverage, limits).decision == "NATIVE"
    # One point of box width below the exact boundary: OCR.
    just_below_coverage = make_page(
        words=1,
        text="word",
        page_width=1000.0,
        page_height=1000.0,
        word_boxes=((0.0, 0.0, 19_999.0, 100_000.0),),
    )
    assert classify_page(just_below_coverage, limits).reason_code == "low_text_coverage"

    # Symbol ratio exactly at the maximum: not above it, so NATIVE.
    exact_symbols = make_page(
        words=4,
        text="@@@@ bbbb cccc dddd ",
        word_boxes=((0.0, 0.0, 595_000.0, 842_000.0),) * 4,
    )
    assert classify_page(exact_symbols, limits).decision == "NATIVE"
    just_above_symbols = make_page(
        words=4,
        text="@@@@@ bbbb cccc dddd ",
        word_boxes=((0.0, 0.0, 595_000.0, 842_000.0),) * 4,
    )
    assert classify_page(just_above_symbols, limits).reason_code == "garbled_text_layer"

    # Image ratio exactly at the minimum with a small text layer: OCR.
    exact_image = make_page(
        words=8,
        text="Footer account statement end of scan page one",
        page_width=1000.0,
        page_height=1000.0,
        word_boxes=tuple((50_000.0 * i, 0.0, 50_000.0 * (i + 1), 25_000.0) for i in range(8)),
        image_area_ratio=0.50,
    )
    assert classify_page(exact_image, limits).reason_code == "mostly_image_little_text"
    just_below_image = make_page(
        words=8,
        text="Footer account statement end of scan page one",
        page_width=1000.0,
        page_height=1000.0,
        word_boxes=tuple((50_000.0 * i, 0.0, 50_000.0 * (i + 1), 25_000.0) for i in range(8)),
        image_area_ratio=0.499999,
    )
    assert classify_page(just_below_image, limits).decision == "NATIVE"

    # Image text coverage exactly at the maximum: not below it, so NATIVE;
    # just below the maximum is OCR-pending for a mostly-image page.
    exact_image_text = make_page(
        words=8,
        text="Footer account statement end of scan page one",
        page_width=1000.0,
        page_height=1000.0,
        word_boxes=tuple((50_000.0 * i, 0.0, 50_000.0 * (i + 1), 125_000.0) for i in range(8)),
        image_area_ratio=1.0,
    )
    assert classify_page(exact_image_text, limits).decision == "NATIVE"
    just_below_image_text = make_page(
        words=8,
        text="Footer account statement end of scan page one",
        page_width=1000.0,
        page_height=1000.0,
        word_boxes=tuple((50_000.0 * i, 0.0, 50_000.0 * (i + 1), 124_999.0) for i in range(8)),
        image_area_ratio=1.0,
    )
    assert classify_page(just_below_image_text, limits).reason_code == "mostly_image_little_text"

    # Word-count minimum is inclusive.
    word_limits = ExtractionLimits(
        min_page_coverage=0.002,
        min_words=3,
        max_symbol_ratio=0.20,
        min_image_area_ratio=0.50,
        max_image_text_coverage=0.05,
    )
    three_words = make_page(
        words=3,
        text="one two three",
        word_boxes=((0.0, 0.0, 595_000.0, 842_000.0),) * 3,
    )
    assert classify_page(three_words, word_limits).decision == "NATIVE"
    two_words = make_page(
        words=2,
        text="one two",
        word_boxes=((0.0, 0.0, 595_000.0, 842_000.0),) * 2,
    )
    assert classify_page(two_words, word_limits).reason_code == "sparse_text_layer"
