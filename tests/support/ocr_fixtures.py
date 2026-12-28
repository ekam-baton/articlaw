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
) -> OcrPageResult:
    """A fake engine result with a box in pixels, origin image, on a digital twin."""
    bbox = BBox(box[0], box[1], box[2], box[3], "pixels", "image", 1000)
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
        page_units="pixels",
        page_origin="image",
        lines=(line,),
        text=text,
        engine_id=engine_id,
        engine_version=engine_version,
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
