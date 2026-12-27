"""Deterministic per-page routing for T-009.

This classifier only sees text/word metrics from the native extraction. It never claims
that a page is usable for T-012; it decides NATIVE or OCR-pending. The job owner/store
maps T-009 failure to UNUSABLE for a failed job.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

PageDecision = Literal["NATIVE", "OCR", "UNUSABLE"]


@dataclass(frozen=True, slots=True)
class PageDecisionValue:
    decision: PageDecision
    reason_code: str


def classify_page(text: str, word_count: int | None = None) -> PageDecisionValue:
    """Classify one extracted page from text metrics.

    Rules are deliberately simple and testable. A page with no text layer, too few words,
    too little non-whitespace, or too many glyph-mapping symbols is OCR-pending, not
    NATIVE. Thresholds are provisional until measured on T-007 fixtures.
    """
    if word_count is None:
        word_count = len(text.split())
    stripped = text.strip()
    if not stripped or word_count == 0:
        return PageDecisionValue("OCR", "no_text_layer")
    if word_count < 3:
        return PageDecisionValue("OCR", "sparse_text_layer")

    non_whitespace = sum(1 for char in text if not char.isspace())
    if non_whitespace / len(text) < 0.35:
        return PageDecisionValue("OCR", "low_text_ratio")

    symbols = sum(1 for char in text if char in "%#@")
    if symbols / len(text) > 0.20:
        return PageDecisionValue("OCR", "garbled_text_layer")
    return PageDecisionValue("NATIVE", "native_text_layer")
