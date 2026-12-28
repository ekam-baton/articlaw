"""Real-PDF routing tests for T-009: CID and scans with footers."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from pypdf import PdfReader, PdfWriter

pytest.importorskip("reportlab")

from reportlab.pdfgen import canvas as rl_canvas  # noqa: E402

from core.pdf.pipeline import extract_pages  # noqa: E402

FIXTURES = Path("eval/fixtures/synthetic_bank")


def _extract(path: Path, *, password: str | None = None):
    return extract_pages(
        str(path),
        input_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        expected_page_count=len(PdfReader(str(path)).pages),
        input_size=path.stat().st_size,
        password=password,
    )


def _text_pdf(path: Path, text: str, *, page_size=(595, 842)) -> None:
    pdf = rl_canvas.Canvas(str(path), pagesize=page_size)
    pdf.drawString(72, 720, text)
    pdf.showPage()
    pdf.save()


def test_real_pdf_cid_routes_to_ocr(tmp_path: Path) -> None:
    # A real PDF with a literal (cid:123) text run. Replacement/private-use are
    # classifier unit cases because reportlab's standard font maps those code points
    # to the glyph "n" in a real PDF; they are exercised directly in
    # test_pdf_classify.py.
    pdf = tmp_path / "cid.pdf"
    _text_pdf(pdf, "(cid:123) invoice number total amount")
    result = _extract(pdf)
    assert result.page_count == 1
    assert result.pages[0].decision == "OCR"
    assert result.pages[0].reason_code == "cid_text_layer"


def test_real_scan_with_footer_routes_to_ocr(tmp_path: Path) -> None:
    source = FIXTURES / "layout_a_001.scanned.pdf"
    reader = PdfReader(str(source))
    page = reader.pages[0]
    width = float(page.mediabox.width)
    height = float(page.mediabox.height)

    footer_path = tmp_path / "footer.pdf"
    footer = rl_canvas.Canvas(str(footer_path), pagesize=(width, height))
    footer.drawString(72, 36, "Footer account statement end of scan page one")
    footer.showPage()
    footer.save()

    footer_reader = PdfReader(str(footer_path))
    merged = PdfWriter()
    merged.add_page(page)
    merged.pages[0].merge_page(footer_reader.pages[0])
    out = tmp_path / "scan_with_footer.pdf"
    with out.open("wb") as handle:
        merged.write(handle)

    result = _extract(out)
    assert result.page_count == 1
    extracted = result.pages[0]
    assert extracted.image_area_ratio > 0.50
    assert extracted.decision == "OCR"
    assert extracted.reason_code == "mostly_image_little_text"
    assert "Footer" in extracted.text
