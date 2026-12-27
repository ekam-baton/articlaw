from __future__ import annotations

import pytest

from core.pdf.classify import classify_page


@pytest.mark.parametrize(
    ("text", "word_count", "decision", "reason"),
    [
        ("Invoice No 12345 total 999.00", 5, "NATIVE", "native_text_layer"),
        ("", 0, "OCR", "no_text_layer"),
        ("   ", 0, "OCR", "no_text_layer"),
        ("Hello", 1, "OCR", "sparse_text_layer"),
        ("%%%% %%%% %%%% %%%% %%%% %%%%", 6, "OCR", "garbled_text_layer"),
        ("a" + " " * 200 + "b", 10, "OCR", "low_text_ratio"),
    ],
)
def test_classify_page(
    text: str,
    word_count: int,
    decision: str,
    reason: str,
) -> None:
    result = classify_page(text, word_count)
    assert result.decision == decision
    assert result.reason_code == reason
