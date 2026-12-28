"""Deterministic per-page routing for T-009.

This classifier sees page geometry, text, and image coverage from extraction. It never
claims that a page is usable for T-012; it decides NATIVE or OCR-pending. The job
owner/store maps T-009 failure to UNUSABLE for a failed job.
"""

from __future__ import annotations

import re
from bisect import bisect_left
from dataclasses import dataclass
from typing import Literal

from core.pdf.limits import ExtractionLimits
from core.pdf.models import PageExtraction

PageDecision = Literal["NATIVE", "OCR", "UNUSABLE"]

_CID_RE = re.compile(r"\(cid:\d+\)")
_REPLACEMENT = "\ufffd"


@dataclass(frozen=True, slots=True)
class PageDecisionValue:
    decision: PageDecision
    reason_code: str


def _union_area(rects: list[tuple[float, float, float, float]]) -> float:
    """Area of the union of axis-aligned rectangles using a y-interval sweep.

    A simple sum of box areas double-counts overlaps. This sweep compresses the y
    coordinates, maintains active cover counts in a segment tree, and integrates the
    active covered length across x.
    """
    if not rects:
        return 0.0
    ys = sorted({y0 for _, y0, _, _ in rects} | {y1 for _, _, _, y1 in rects})
    if len(ys) < 2:
        return 0.0
    interval_count = len(ys) - 1
    cover = [0] * (4 * interval_count)
    covered_length = [0.0] * (4 * interval_count)

    def update(node: int, left: int, right: int, ql: int, qr: int, delta: int) -> None:
        if ql >= right or qr <= left:
            return
        if ql <= left and right <= qr:
            cover[node] += delta
        else:
            middle = (left + right) // 2
            update(node * 2, left, middle, ql, qr, delta)
            update(node * 2 + 1, middle, right, ql, qr, delta)
        if cover[node] > 0:
            covered_length[node] = ys[right] - ys[left]
        elif right - left == 1:
            covered_length[node] = 0.0
        else:
            covered_length[node] = covered_length[node * 2] + covered_length[node * 2 + 1]

    events: dict[float, list[tuple[int, int, int]]] = {}
    for x0, y0, x1, y1 in rects:
        if x1 <= x0 or y1 <= y0:
            continue
        y0_index = bisect_left(ys, y0)
        y1_index = bisect_left(ys, y1)
        if y0_index >= y1_index:
            continue
        events.setdefault(x0, []).append((y0_index, y1_index, 1))
        events.setdefault(x1, []).append((y0_index, y1_index, -1))

    total = 0.0
    previous_x: float | None = None
    for x in sorted(events):
        if previous_x is not None:
            total += (x - previous_x) * covered_length[1]
        for y0_index, y1_index, delta in events[x]:
            update(1, 0, interval_count, y0_index, y1_index, delta)
        previous_x = x
    return total


def _page_coverage(page: PageExtraction) -> float:
    """Fraction of the page rectangle covered by the union of word boxes, clipped.

    Boxes are assumed to be in the same coordinate units as page_width/page_height, which
    PageExtraction validates. Overlapping or repeated boxes are unioned, so stacked or
    repeated text cannot inflate coverage. The ratio is capped at 1.0.
    """
    page_area = page.page_width * page.page_height
    if page_area <= 0:
        return 0.0
    rects: list[tuple[float, float, float, float]] = []
    for word in page.words:
        x0, y0, x1, y1 = word.bbox.to_float()
        x0 = max(0.0, min(x0, page.page_width))
        y0 = max(0.0, min(y0, page.page_height))
        x1 = max(0.0, min(x1, page.page_width))
        y1 = max(0.0, min(y1, page.page_height))
        if x1 > x0 and y1 > y0:
            rects.append((x0, y0, x1, y1))
    return min(1.0, _union_area(rects) / page_area)


def _has_cid(text: str) -> bool:
    return _CID_RE.search(text) is not None


def _has_replacement(text: str) -> bool:
    return _REPLACEMENT in text


def _has_private_use(text: str) -> bool:
    """BMP private use plus the two private-use planes."""
    for char in text:
        code = ord(char)
        if 0xE000 <= code <= 0xF8FF:
            return True
        if 0xF0000 <= code <= 0xFFFFD:
            return True
        if 0x100000 <= code <= 0x10FFFD:
            return True
    return False


def classify_page(
    page: PageExtraction,
    limits: ExtractionLimits | None = None,
) -> PageDecisionValue:
    """Classify one extracted page from its text, words, page geometry, and image area.

    A page with no text layer, too few words, too little page coverage, a CID/replacement/
    private-use encoding failure, or a mostly-image page with only a little text is
    OCR-pending, not NATIVE. Coverage and image area use clipped rectangles, so sparse
    hidden text on a large scanned-looking page is caught. Thresholds come from
    ``limits``; a value equal to a boundary takes the non-OCR branch unless another
    condition applies.
    """
    limits = limits or ExtractionLimits()
    if not page.text.strip() or not page.words:
        return PageDecisionValue("OCR", "no_text_layer")
    coverage = _page_coverage(page)
    if (
        page.image_area_ratio >= limits.min_image_area_ratio
        and coverage < limits.max_image_text_coverage
    ):
        return PageDecisionValue("OCR", "mostly_image_little_text")
    if len(page.words) < limits.min_words:
        return PageDecisionValue("OCR", "sparse_text_layer")
    if coverage < limits.min_page_coverage:
        return PageDecisionValue("OCR", "low_text_coverage")
    if _has_cid(page.text):
        return PageDecisionValue("OCR", "cid_text_layer")
    if _has_replacement(page.text):
        return PageDecisionValue("OCR", "replacement_character")
    if _has_private_use(page.text):
        return PageDecisionValue("OCR", "private_use_character")
    symbols = sum(1 for char in page.text if char in "%#@")
    if symbols / len(page.text) > limits.max_symbol_ratio:
        return PageDecisionValue("OCR", "garbled_text_layer")
    return PageDecisionValue("NATIVE", "native_text_layer")
