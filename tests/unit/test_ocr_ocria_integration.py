"""Optional requires_ocria integration test on a synthetic PDF.

Skipped unless the optional OCRia/LiteParse runtime and ocria-nano model are
installed. Run after the explicit T-011 install command. The test blocks the
network so it also checks that first use does not download.
"""

from __future__ import annotations

import socket
from pathlib import Path

import pytest
from pypdf import PdfWriter

from core.ocr.adapters.liteparse_ocria import LiteParseOcrEngine
from core.ocr.models import OcrOptions, OcrPageRef

pytestmark = pytest.mark.requires_ocria


def _make_pdf(path: Path, pages: int = 2) -> Path:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=612, height=792)
    with path.open("wb") as handle:
        writer.write(handle)
    return path


def _refs(pdf: Path, page_count: int) -> list[OcrPageRef]:
    import hashlib

    digest = hashlib.sha256(pdf.read_bytes()).hexdigest()
    return [
        OcrPageRef(
            input_path=pdf,
            input_sha256=digest,
            page_number=number,
            page_count=page_count,
            page_width=612.0,
            page_height=792.0,
            page_units="points",
            page_origin="pdf",
        )
        for number in range(1, page_count + 1)
    ]


def test_requires_ocria_synthetic_scan_needs_installed_runtime(
    tmp_path: Path,
) -> None:
    engine = LiteParseOcrEngine()
    if engine.availability() != "INSTALLED":
        pytest.skip(
            "requires the optional OCRia/LiteParse runtime and ocria-nano model; "
            "run after the explicit T-011 install command"
        )

    pdf = _make_pdf(tmp_path / "synthetic.pdf", pages=2)
    pages = _refs(pdf, page_count=2)

    real_socket = socket.socket
    real_create_connection = socket.create_connection

    def blocked(*args: object, **kwargs: object) -> None:
        raise OSError("network blocked during requires_ocria integration test")

    socket.socket = blocked  # type: ignore[assignment]
    socket.create_connection = blocked  # type: ignore[assignment]
    try:
        result = engine.parse_batch(
            pages,
            OcrOptions(),
            batch_size=2,
            timeout=120,
        )
        assert [page.page_number for page in result.pages] == [1, 2]
        assert result.containment.startswith("subprocess timeout")
        for page in result.pages:
            assert page.engine_id == "liteparse-ocria"
            assert page.engine_version == engine.engine_version
            assert page.text
            assert page.lines
    finally:
        socket.socket = real_socket
        socket.create_connection = real_create_connection
