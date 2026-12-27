"""Deterministic per-page routing for T-009.

This classifier sees page geometry and word boxes from native extraction. It never claims
that a page is usable for T-012; it decides NATIVE or OCR-pending. The job owner/store
maps T-009 failure to UNUSABLE for a failed job.
"""

from __future__ import annotations

from bisect import bisect_left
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
