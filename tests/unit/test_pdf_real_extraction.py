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
