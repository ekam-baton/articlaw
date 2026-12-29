"""T-012 deterministic bank-statement parser tests: golden, OCR provenance, protected PDFs."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest
from pypdf import PdfReader

from core.bank.parser import BankParseError, parse_pages, parse_pdf
from core.ocr.models import FakeOcrEngine, OcrLine, OcrPageResult
from core.pdf.models import BBox, PageExtraction, SourceRef, Word
from core.pdf.pipeline import extract_pages

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "eval" / "fixtures" / "synthetic_bank"
SHA = "0" * 64
PASSPHRASE = "synthetic-test-only"  # noqa: S105


def _word(
    text: str, x: float, y: float, size: int = 8, bold: bool = False, align: str = "l"
) -> Word:
    if align == "r":
        x0, x1 = max(0.0, x - 40.0), x
    else:
        x0, x1 = x, x + max(2.0, len(text) * size * 0.55)
    return Word(
        text=text,
        bbox=BBox(
            int(x0 * 1000),
            int(y * 1000),
            int(x1 * 1000),
            int((y + 7) * 1000),
            units="pixels",
            origin="image",
        ),
        source=SourceRef(
            input_sha256=SHA,
            page=1,
            origin="NATIVE",
            engine="fake",
            engine_version="1",
        ),
    )


def _page_a(rows: list[dict[str, str]], opening: str, closing: str) -> PageExtraction:
    words = [_word("Northwind Example Bank (fictional)", 40, 40)]
    words += [
        _word("Date", 40, 150),
        _word("Narration", 100, 150),
        _word("Chq/Ref No.", 255, 150),
        _word("Withdrawal", 325, 150),
        _word("Deposit", 395, 150),
        _word("Balance", 465, 150),
    ]
    y = 166
    words += [_word("Opening Balance", 103, y - 4), _word(opening, 462, y - 4, align="r")]
    y += 14
    for row in rows:
        y += 14
        words += [
            _word(row["date"], 43, y - 4),
            _word(row["description"], 103, y - 4),
            _word(row["reference"], 258, y - 4),
        ]
        if row.get("debit"):
            words.append(_word(row["debit"], 392, y - 4, align="r"))
        if row.get("credit"):
            words.append(_word(row["credit"], 462, y - 4, align="r"))
        words.append(_word(row["balance"], 552, y - 4, align="r"))
        if row.get("continuation"):
            words.append(_word(row["continuation"], 103, y + 6))
    y += 14
    words += [_word("Closing Balance", 103, y - 4), _word(closing, 552, y - 4, align="r")]
    return PageExtraction(
        page_number=1,
        page_width=595,
        page_height=842,
        rotation=0,
        words=tuple(words),
        text=" ".join(word.text for word in words),
        decision="NATIVE",
        reason_code="pdfminer_text_layer",
        engine="fake",
        engine_version="1",
        page_units="pixels",
        image_area_ratio=0.0,
    )


def _page_b(rows: list[dict[str, str]], opening: str, closing: str) -> PageExtraction:
    words = [_word("Lumen Demo Co-operative Bank (fictional)", 42, 46)]
    y = 122
    words += [
        _word("Opening balance", 310, y),
        _word(opening, 545, y, align="r"),
        _word("Total debits", 310, y + 12),
        _word("0.00", 545, y + 12, align="r"),
        _word("Total credits", 310, y + 24),
        _word("0.00", 545, y + 24, align="r"),
        _word("Closing balance", 310, y + 36, bold=True),
        _word(closing, 545, y + 36, align="r"),
    ]
    head = 202
    words += [
        _word("Txn Date", 42, head),
        _word("Particulars", 112, head),
        _word("Credit", 400, head, align="r"),
        _word("Debit", 470, head, align="r"),
        _word("Running Balance", 550, head, align="r"),
    ]
    y = head + 5
    for row in rows:
        y += 28
        words += [
            _word(row["date"], 42, y - 14),
            _word(row["description"], 112, y - 14),
        ]
        if row.get("credit"):
            words.append(_word(row["credit"], 400, y - 14, align="r"))
        if row.get("debit"):
            words.append(_word(row["debit"], 470, y - 14, align="r"))
        words.append(_word(row["balance"], 550, y - 14, align="r"))
        words.append(_word("Ref " + row["reference"], 112, y - 4, size=7))
    return PageExtraction(
        page_number=1,
        page_width=595,
        page_height=842,
        rotation=0,
        words=tuple(words),
        text=" ".join(word.text for word in words),
        decision="NATIVE",
        reason_code="pdfminer_text_layer",
        engine="fake",
        engine_version="1",
        page_units="pixels",
        image_area_ratio=0.0,
    )


def _truth(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.truth.json").read_text(encoding="utf-8"))


def _assert_matches(result, truth: dict) -> None:
    assert result.status == "PARSED"
    assert len(result.rows) == len(truth["transactions"])
    for row, expected in zip(result.rows, truth["transactions"], strict=True):
        assert row.n == expected["n"]
        assert row.date.isoformat() == expected["date"]
        assert row.description == expected["description"]
        assert row.reference == expected["reference"]
        assert (row.debit is None) == (expected["debit"] is None)
        assert (row.credit is None) == (expected["credit"] is None)
        if row.debit is not None:
            assert str(row.debit) == expected["debit"]
        if row.credit is not None:
            assert str(row.credit) == expected["credit"]
        assert str(row.balance) == expected["balance"]
    assert str(result.opening_balance) == truth["opening_balance"]
    assert str(result.closing_balance) == truth["closing_balance"]
    assert str(result.total_debits) == truth["total_debits"]
    assert str(result.total_credits) == truth["total_credits"]


def _ocr_engine(digital_pdf: Path, scanned_pdf: Path) -> FakeOcrEngine:
    """Build a deterministic OCR twin from the digital twin, scaled to scan geometry."""

    def pages(pdf: Path):
        data = pdf.read_bytes()
        count = len(PdfReader(str(pdf)).pages)
        return extract_pages(
            pdf,
            input_sha256=hashlib.sha256(data).hexdigest(),
            expected_page_count=count,
            input_size=len(data),
        )

    scanned_pages = {page.page_number: page for page in pages(scanned_pdf).pages}
    digital_pages = {page.page_number: page for page in pages(digital_pdf).pages}
    results: dict[int, OcrPageResult] = {}
    for number, scanned in scanned_pages.items():
        digital = digital_pages[number]
        scale_x = scanned.page_width / digital.page_width
        scale_y = scanned.page_height / digital.page_height
        height = scanned.page_height
        lines = []
        for word in digital.words:
            x0, y0, x1, y1 = word.bbox.to_float()
            bbox = BBox(
                int(x0 * scale_x * 1000),
                int((height - (y1 * scale_y)) * 1000),
                int(x1 * scale_x * 1000),
                int((height - (y0 * scale_y)) * 1000),
                units="points",
                origin="image",
            )
            lines.append(
                OcrLine(
                    text=word.text,
                    bbox=bbox,
                    confidence=0.99,
                    origin="OCR",
                    engine_id="fake",
                    engine_version="test",
                )
            )
        results[number] = OcrPageResult(
            page_number=number,
            page_width=scanned.page_width,
            page_height=scanned.page_height,
            page_units=scanned.page_units,
            page_origin="image",
            lines=tuple(lines),
            text=digital.text,
            engine_id="fake",
            engine_version="test",
        )
    return FakeOcrEngine(results)


@pytest.mark.parametrize(
    ("name", "layout"),
    (
        ("layout_a_001", "layout_a"),
        ("layout_b_001", "layout_b"),
    ),
)
def test_digital_fixtures_match_truth(name: str, layout: str) -> None:
    result = parse_pdf(FIXTURES / f"{name}.digital.pdf")
    _assert_matches(result, _truth(name))


@pytest.mark.parametrize(
    ("name", "layout"), (("layout_a_001", "layout_a"), ("layout_b_001", "layout_b"))
)
def test_scanned_fixtures_use_fake_ocr_and_keep_provenance(name: str, layout: str) -> None:
    result = parse_pdf(
        FIXTURES / f"{name}.scanned.pdf",
        ocr_engine=_ocr_engine(
            FIXTURES / f"{name}.digital.pdf",
            FIXTURES / f"{name}.scanned.pdf",
        ),
    )
    _assert_matches(result, _truth(name))
    for row in result.rows:
        assert row.sources.date.origin == "OCR"
        assert row.sources.description.origin == "OCR"
        assert row.sources.reference.origin == "OCR"
        assert row.sources.balance.origin == "OCR"
        if row.debit is not None:
            assert row.sources.debit.origin == "OCR"
        if row.credit is not None:
            assert row.sources.credit.origin == "OCR"
        assert row.sources.date.input_sha256 == result.input_sha256


def test_protected_fixture_uses_documented_password() -> None:
    result = parse_pdf(
        FIXTURES / "layout_a_protected_001.protected.pdf",
        password=PASSPHRASE,
    )
    _assert_matches(result, _truth("layout_a_protected_001"))


def test_unknown_layout_has_no_rows(tmp_path: Path) -> None:
    pytest.importorskip("reportlab.pdfgen")
    from reportlab.pdfgen import canvas

    path = tmp_path / "unknown.pdf"
    pdf = canvas.Canvas(str(path))
    pdf.drawString(72, 760, "Other Bank (fictional)")
    pdf.drawString(72, 720, "Date Narration Reference Debit Credit Balance")
    pdf.drawString(72, 700, "01/01/2026 SOME TXN SYN000001 100.00 200.00 300.00")
    pdf.save()
    result = parse_pdf(path)
    assert result.status == "UNKNOWN_LAYOUT"
    assert result.rows == ()
    assert result.opening_balance is None
    assert result.closing_balance is None


def test_multiline_narration_is_appended() -> None:
    rows = [
        {
            "date": "01/01/2026",
            "description": "UPI-DEMO MERCHANT 27",
            "continuation": "CONTINUATION DETAIL",
            "reference": "SYN000001",
            "debit": "100.00",
            "balance": "1,000.00",
        },
        {
            "date": "02/01/2026",
            "description": "NEFT-SYNTH CUSTOMER",
            "reference": "SYN000002",
            "credit": "50.00",
            "balance": "950.00",
        },
    ]
    page = _page_a(rows, "900.00", "950.00")
    result = parse_pages([page], input_sha256=SHA, page_count=1)
    assert result.status == "PARSED"
    assert result.rows[0].description == "UPI-DEMO MERCHANT 27 CONTINUATION DETAIL"
    assert result.rows[1].date.isoformat() == "2026-01-02"


def test_malformed_amount_raises_without_partial_rows() -> None:
    rows = [
        {
            "date": "01/01/2026",
            "description": "BAD AMOUNT",
            "reference": "SYN000001",
            "debit": "not-an-amount",
            "balance": "1,000.00",
        }
    ]
    page = _page_a(rows, "900.00", "900.00")
    with pytest.raises(BankParseError):
        parse_pages([page], input_sha256=SHA, page_count=1)


def test_cli_json_and_unknown_exit_code(tmp_path: Path) -> None:
    pytest.importorskip("reportlab.pdfgen")
    pdf = FIXTURES / "layout_a_001.digital.pdf"
    completed = subprocess.run(  # noqa: S603
        [sys.executable, str(ROOT / "tools" / "bank_statement.py"), str(pdf)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0
    payload = json.loads(completed.stdout)
    assert payload["status"] == "PARSED"
    assert len(payload["transactions"]) == 24

    from reportlab.pdfgen import canvas

    unknown = tmp_path / "unknown.pdf"
    pdf_file = canvas.Canvas(str(unknown))
    pdf_file.drawString(72, 720, "Other Bank (fictional)")
    pdf_file.save()
    completed = subprocess.run(  # noqa: S603
        [sys.executable, str(ROOT / "tools" / "bank_statement.py"), str(unknown)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 2
    assert json.loads(completed.stdout)["status"] == "UNKNOWN_LAYOUT"
