from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

pytest.importorskip("pdfminer.high_level")

from pypdf import PdfReader

from core.pdf.dependency import check_pdf_dependencies
from core.pdf.pipeline import extract_pages

FIXTURES = Path(__file__).resolve().parents[2] / "eval/fixtures/synthetic_bank"


def _input_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_real_pdfminer_extracts_digital_fixture() -> None:
    check_pdf_dependencies()
    path = FIXTURES / "layout_b_001.digital.pdf"
    expected_pages = len(PdfReader(str(path)).pages)
    result = extract_pages(
        path,
        input_sha256=_input_sha256(path),
        expected_page_count=expected_pages,
        input_size=path.stat().st_size,
    )
    assert result.page_count == expected_pages
    assert any(page.decision == "NATIVE" for page in result.pages)
    assert any(page.words for page in result.pages)
    assert "SYNTHETIC" in result.pages[0].text.upper()
    words = [word for page in result.pages for word in page.words]
    assert any(word.font_name is not None and word.font_size is not None for word in words)


def test_real_pdfminer_routes_scanned_fixture_to_ocr_pending() -> None:
    check_pdf_dependencies()
    path = FIXTURES / "layout_a_001.scanned.pdf"
    expected_pages = len(PdfReader(str(path)).pages)
    result = extract_pages(
        path,
        input_sha256=_input_sha256(path),
        expected_page_count=expected_pages,
        input_size=path.stat().st_size,
    )
    assert result.page_count == expected_pages
    assert all(page.decision == "OCR" for page in result.pages)
    assert all(page.reason_code == "no_text_layer" for page in result.pages)


def _write_rotated_pdf(path: Path) -> None:
    """Create a 90-degree-rotated PDF with one text line."""
    pytest.importorskip("reportlab.pdfgen")
    from pypdf import PdfReader, PdfWriter
    from reportlab.pdfgen import canvas

    raw = path.with_suffix(".raw.pdf")
    writer_pdf = canvas.Canvas(str(raw), pagesize=(595, 842))
    writer_pdf.drawString(72, 720, "ROTATED PDF TEXT SAMPLE")
    writer_pdf.showPage()
    writer_pdf.save()

    reader = PdfReader(str(raw))
    reader.pages[0].rotate(90)
    out = PdfWriter()
    out.add_page(reader.pages[0])
    with path.open("wb") as handle:
        out.write(handle)
    raw.unlink()


def test_real_pdfminer_rotated_page_boxes_are_within_page_bounds(tmp_path: Path) -> None:
    check_pdf_dependencies()
    path = tmp_path / "rotated.pdf"
    _write_rotated_pdf(path)
    result = extract_pages(
        path,
        input_sha256=_input_sha256(path),
        expected_page_count=1,
        input_size=path.stat().st_size,
    )
    assert result.page_count == 1
    page = result.pages[0]
    assert page.decision == "NATIVE"
    assert "ROTATED" in page.text.upper()
    tolerance = 1e-6 * max(1.0, page.page_width, page.page_height)
    for word in page.words:
        x0, y0, x1, y1 = word.bbox.to_float()
        assert -tolerance <= x0 <= page.page_width + tolerance
        assert -tolerance <= y0 <= page.page_height + tolerance
        assert -tolerance <= x1 <= page.page_width + tolerance
        assert -tolerance <= y1 <= page.page_height + tolerance
