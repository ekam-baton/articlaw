"""Deterministic per-page routing for T-009.

This classifier sees page geometry and word boxes from native extraction. It never claims
that a page is usable for T-012; it decides NATIVE or OCR-pending. The job owner/store
maps T-009 failure to UNUSABLE for a failed job.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from core.pdf.models import PageExtraction

PageDecision = Literal["NATIVE", "OCR", "UNUSABLE"]

# Provisional: below this fraction of the page rectangle covered by word boxes, a page
# is treated as sparse/hidden-text and routed to OCR. Measure before fixing.
MIN_PAGE_COVERAGE = 0.002


@dataclass(frozen=True, slots=True)
class PageDecisionValue:
    decision: PageDecision
    reason_code: str


def _page_coverage(page: PageExtraction) -> float:
    """Fraction of the page rectangle covered by word boxes, clipped to the page.

    Boxes are assumed to be in the same coordinate units as page_width/page_height, which
    PageExtraction validates. Overlapping boxes are not de-duplicated; coverage is a
    conservative signal and the ratio is capped at 1.0.
    """
    page_area = page.page_width * page.page_height
    if page_area <= 0:
        return 0.0
    covered = 0.0
    for word in page.words:
        x0, y0, x1, y1 = word.bbox.to_float()
        x0 = max(0.0, min(x0, page.page_width))
        y0 = max(0.0, min(y0, page.page_height))
        x1 = max(0.0, min(x1, page.page_width))
        y1 = max(0.0, min(y1, page.page_height))
        covered += max(0.0, x1 - x0) * max(0.0, y1 - y0)
    return min(1.0, covered / page_area)


def classify_page(page: PageExtraction) -> PageDecisionValue:
    """Classify one extracted page from its text, words, and page geometry.

    A page with no text layer, too few words, or very little page coverage is OCR-pending,
    not NATIVE. Coverage uses text boxes clipped to the page rectangle instead of a
    text-whitespace ratio, so sparse hidden text on a large scanned-looking page is caught.
    """
    if not page.text.strip() or not page.words:
        return PageDecisionValue("OCR", "no_text_layer")
    if len(page.words) < 3:
        return PageDecisionValue("OCR", "sparse_text_layer")
    if _page_coverage(page) < MIN_PAGE_COVERAGE:
        return PageDecisionValue("OCR", "low_text_coverage")

    symbols = sum(1 for char in page.text if char in "%#@")
    if symbols / len(page.text) > 0.20:
        return PageDecisionValue("OCR", "garbled_text_layer")
    return PageDecisionValue("NATIVE", "native_text_layer")
