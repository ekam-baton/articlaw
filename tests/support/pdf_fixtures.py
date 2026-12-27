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
) -> PageExtraction:
    if text is None:
        text = " ".join(f"word{i}" for i in range(1, words + 1))
    word_objects = tuple(
        Word(
            text=f"word{i}",
            bbox=BBox(
                x0=i * 1000,
                y0=0,
                x1=i * 1000 + 900,
                y1=1000,
                units="points",
                origin="pdf",
            ),
            source=_source(page_number),
        )
        for i in range(1, words + 1)
    )
    return PageExtraction(
        page_number=page_number,
        page_width=595.0,
        page_height=842.0,
        rotation=0,
        words=word_objects,
        text=text,
        decision=decision,  # type: ignore[arg-type]
        reason_code=reason_code,
        engine="fake",
        engine_version="1.0",
    )


def make_result(*pages: PageExtraction) -> ExtractionResult:
    return ExtractionResult(
        input_sha256=INPUT_SHA256,
        page_count=len(pages),
        library="fake",
        library_version="1.0",
        pages=tuple(pages),
    )
