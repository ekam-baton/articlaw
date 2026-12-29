"""Synthetic OCR fixtures: digital twin boxes plus truth text. No client data."""

from __future__ import annotations

from core.ocr.models import OcrLine, OcrPageResult
from core.pdf.models import BBox, ExtractionResult, PageExtraction


def ocr_page(
    page_number: int,
    text: str,
    box: tuple[float, float, float, float],
    *,
    engine_id: str = "fake",
    engine_version: str = "test",
    page_width: float = 612.0,
    page_height: float = 792.0,
    confidence: float = 0.99,
    page_units: str = "pixels",
    page_origin: str = "image",
    bbox_units: str | None = None,
    bbox_origin: str | None = None,
    dpi: int | None = None,
) -> OcrPageResult:
    """A fake engine result with a box, on a digital twin.

    ``page_units``/``page_origin`` and ``bbox_units``/``bbox_origin`` must agree with the
    engine's output convention; the defaults are the old image-pixel convention.
    """
    if bbox_units is None:
        bbox_units = page_units
    if bbox_origin is None:
        bbox_origin = page_origin
    bbox = BBox(box[0], box[1], box[2], box[3], bbox_units, bbox_origin, 1000)
    line = OcrLine(
        text=text,
        bbox=bbox,
        confidence=confidence,
        origin="OCR",
        engine_id=engine_id,
        engine_version=engine_version,
    )
    return OcrPageResult(
        page_number=page_number,
        page_width=page_width,
        page_height=page_height,
        page_units=page_units,  # type: ignore[arg-type]
        page_origin=page_origin,  # type: ignore[arg-type]
        lines=(line,),
        text=text,
        engine_id=engine_id,
        engine_version=engine_version,
        dpi=dpi,
    )


def t009_extraction(
    input_sha256: str,
    page_count: int,
    *,
    ocr_pages: set[int] | None = None,
    text: str = "native",
) -> ExtractionResult:
    """A T-009-shaped extraction with OCR-pending and native pages."""
    ocr_pages = ocr_pages or set()
    pages = []
    for page_number in range(1, page_count + 1):
        decision = "OCR" if page_number in ocr_pages else "NATIVE"
        reason = "ocr_pending" if decision == "OCR" else "pdfminer_text_layer"
        pages.append(
            PageExtraction(
                page_number,
                612.0,
                792.0,
                0,
                (),
                text if page_number not in ocr_pages else "native-ocr-pending",
                decision,
                reason,
                "t009-test",
                "1",
            )
        )
    return ExtractionResult(input_sha256, page_count, "t009-test", "1", tuple(pages))
