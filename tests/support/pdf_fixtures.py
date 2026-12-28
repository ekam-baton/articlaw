"""Shared builders for T-009 tests using a fake extractor."""

from __future__ import annotations

from core.pdf.models import BBox, ExtractionResult, PageExtraction, SourceRef, Word

INPUT_SHA256 = "0" * 64


def _source(page: int, origin: str = "NATIVE") -> SourceRef:
    return SourceRef(
        input_sha256=INPUT_SHA256,
        page=page,
        origin=origin,  # type: ignore[arg-type]
        engine="fake",
        engine_version="1.0",
    )


def make_page(
    page_number: int = 1,
    *,
    words: int = 2,
    text: str | None = None,
    decision: str = "NATIVE",
    reason_code: str = "native_text_layer",
    page_width: float = 595.0,
    page_height: float = 842.0,
    rotation: int = 0,
    word_box: tuple[float, float, float, float] = (50_000.0, 50_000.0, 250_000.0, 150_000.0),
    word_boxes: tuple[tuple[float, float, float, float], ...] | None = None,
    page_units: str = "points",
    image_area_ratio: float = 0.0,
) -> PageExtraction:
    if text is None:
        text = " ".join(f"word{i}" for i in range(1, words + 1))
    boxes = word_boxes if word_boxes is not None else (word_box,) * words
    if len(boxes) != words:
        raise ValueError("word_boxes must match the word count")
    origin = "pdf" if page_units == "points" else "image"
    word_objects = tuple(
        Word(
            text=f"word{i}",
            bbox=BBox(
                x0=x0,
                y0=y0,
                x1=x1,
                y1=y1,
                units=page_units,  # type: ignore[arg-type]
                origin=origin,  # type: ignore[arg-type]
                scale=1000,
            ),
            source=_source(page_number),
        )
        for i, (x0, y0, x1, y1) in enumerate(boxes, start=1)
    )
    return PageExtraction(
        page_number=page_number,
        page_width=page_width,
        page_height=page_height,
        rotation=rotation,
        words=word_objects,
        text=text,
        decision=decision,  # type: ignore[arg-type]
        reason_code=reason_code,
        engine="fake",
        engine_version="1.0",
        page_units=page_units,  # type: ignore[arg-type]
        image_area_ratio=image_area_ratio,
    )


def make_result(*pages: PageExtraction) -> ExtractionResult:
    return ExtractionResult(
        input_sha256=INPUT_SHA256,
        page_count=len(pages),
        library="fake",
        library_version="1.0",
        pages=tuple(pages),
    )
