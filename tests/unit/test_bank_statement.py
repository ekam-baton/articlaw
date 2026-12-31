"""T-012 deterministic bank-statement parser tests: golden, OCR provenance, protected PDFs."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest
from pypdf import PdfReader

from core.bank.parser import BankParseError, parse_pages, parse_pdf
from core.ocr.models import (
    FakeOcrEngine,
    NullOcrEngine,
    OcrLine,
    OcrOptions,
    OcrPageRef,
    OcrPageResult,
)
from core.pdf.models import BBox, PageExtraction, SourceRef, Word
from core.pdf.pipeline import extract_pages

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "eval" / "fixtures" / "synthetic_bank"
SHA = "0" * 64
PASSPHRASE = "synthetic-test-only"  # noqa: S105


def _word(
    text: str,
    x: float,
    y: float,
    size: int = 8,
    bold: bool = False,
    align: str = "l",
    page: int = 1,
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
            page=page,
            origin="NATIVE",
            engine="fake",
            engine_version="1",
        ),
    )


def _page_a(
    rows: list[dict[str, str]],
    opening: str,
    closing: str,
    page_number: int = 1,
    *,
    include_header_bank: bool = True,
    post_closing: list[dict[str, str]] | None = None,
    pre_header: list[str] | None = None,
    page_width: int = 595,
) -> PageExtraction:
    def word(
        text: str,
        x: float,
        y: float,
        size: int = 8,
        bold: bool = False,
        align: str = "l",
    ) -> Word:
        return _word(text, x, y, size=size, bold=bold, align=align, page=page_number)

    words = []
    if pre_header:
        for index, text in enumerate(pre_header):
            words.append(word(text, 40, 20 + index * 14))
    if include_header_bank:
        words.append(word("Northwind Example Bank (fictional)", 40, 40))
    words += [
        word("Date", 40, 150),
        word("Narration", 100, 150),
        word("Chq/Ref No.", 255, 150),
        word("Withdrawal", 325, 150),
        word("Deposit", 395, 150),
        word("Balance", 465, 150),
    ]
    y = 166
    words += [word("Opening Balance", 103, y - 4), word(opening, 462, y - 4, align="r")]
    y += 14
    for row in rows:
        y += 14 + int(row.get("gap_before", 0))
        if row.get("date"):
            words.append(word(row["date"], 43, y - 4))
        description_text = row.get("description", "")
        if description_text:
            words.append(word(description_text, 103, y - 4))
        reference_text = row.get("reference", "")
        if reference_text:
            words.append(word(reference_text, 258, y - 4))
        if row.get("debit"):
            words.append(word(row["debit"], 392, y - 4, align="r"))
        if row.get("credit"):
            words.append(word(row["credit"], 462, y - 4, align="r"))
        if row.get("balance"):
            words.append(word(row["balance"], 552, y - 4, align="r"))
        if row.get("continuation"):
            words.append(word(row["continuation"], 103, y + 6))
        if row.get("continuation_debit"):
            words.append(word(row["continuation_debit"], 392, y + 6, align="r"))
        if row.get("continuation_credit"):
            words.append(word(row["continuation_credit"], 462, y + 6, align="r"))
        if row.get("continuation_balance"):
            words.append(word(row["continuation_balance"], 552, y + 6, align="r"))
        if row.get("outside"):
            words.append(word(row["outside"], 560, y - 4))
    y += 14
    words += [word("Closing Balance", 103, y - 4), word(closing, 552, y - 4, align="r")]
    for entry in post_closing or []:
        y += 14
        if entry.get("date"):
            words.append(word(entry["date"], 43, y - 4))
        description_text = entry.get("description", "")
        if description_text:
            words.append(word(description_text, 103, y - 4))
        reference_text = entry.get("reference", "")
        if reference_text:
            words.append(word(reference_text, 258, y - 4))
        if entry.get("debit"):
            words.append(word(entry["debit"], 392, y - 4, align="r"))
        if entry.get("credit"):
            words.append(word(entry["credit"], 462, y - 4, align="r"))
        if entry.get("balance"):
            words.append(word(entry["balance"], 552, y - 4, align="r"))
    return PageExtraction(
        page_number=page_number,
        page_width=page_width,
        page_height=842,
        rotation=0,
        words=tuple(words),
        text=" ".join(item.text for item in words),
        decision="NATIVE",
        reason_code="pdfminer_text_layer",
        engine="fake",
        engine_version="1",
        page_units="pixels",
        image_area_ratio=0.0,
    )


def _page_b(
    rows: list[dict[str, str]],
    opening: str,
    closing: str,
    *,
    total_debits: str | None = None,
    total_credits: str | None = None,
    page_number: int = 1,
) -> PageExtraction:
    from core import money

    def word(
        text: str,
        x: float,
        y: float,
        size: int = 8,
        bold: bool = False,
        align: str = "l",
    ) -> Word:
        return _word(text, x, y, size=size, bold=bold, align=align, page=page_number)

    if total_debits is None:
        total_debits = (
            f"{money.total(money.parse_amount(r['debit']) for r in rows if r.get('debit')):,.2f}"
        )
    if total_credits is None:
        total_credits = (
            f"{money.total(money.parse_amount(r['credit']) for r in rows if r.get('credit')):,.2f}"
        )
    words = [word("Lumen Demo Co-operative Bank (fictional)", 42, 46)]
    y = 122
    words += [
        word("Opening balance", 120, y),
        word(opening, 545, y, align="r"),
        word("Total debits", 120, y + 12),
        word(total_debits, 545, y + 12, align="r"),
        word("Total credits", 120, y + 24),
        word(total_credits, 545, y + 24, align="r"),
        word("Closing balance", 120, y + 36, bold=True),
        word(closing, 545, y + 36, align="r"),
    ]
    head = 202
    words += [
        word("Txn Date", 42, head),
        word("Particulars", 112, head),
        word("Credit", 400, head, align="r"),
        word("Debit", 470, head, align="r"),
        word("Running Balance", 550, head, align="r"),
    ]
    y = head + 5
    for row in rows:
        y += 28
        words += [
            word(row["date"], 42, y - 14),
            word(row["description"], 112, y - 14),
        ]
        if row.get("credit"):
            words.append(word(row["credit"], 400, y - 14, align="r"))
        if row.get("debit"):
            words.append(word(row["debit"], 470, y - 14, align="r"))
        words.append(word(row["balance"], 550, y - 14, align="r"))
        words.append(word("Ref " + row["reference"], 112, y - 4, size=7))
        if row.get("continuation"):
            words.append(word(row["continuation"], 112, y + 6, size=7))
        if row.get("continuation_credit"):
            words.append(word(row["continuation_credit"], 400, y + 6, align="r"))
        if row.get("continuation_debit"):
            words.append(word(row["continuation_debit"], 470, y + 6, align="r"))
        if row.get("continuation_balance"):
            words.append(word(row["continuation_balance"], 550, y + 6, align="r"))
    return PageExtraction(
        page_number=page_number,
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
        ocr_origin = "pdf" if scanned.page_units == "points" else "image"
        lines = []
        for word in digital.words:
            x0, y0, x1, y1 = word.bbox.to_float()
            if ocr_origin == "image":
                box_y0 = height - (y1 * scale_y)
                box_y1 = height - (y0 * scale_y)
            else:
                box_y0 = y0 * scale_y
                box_y1 = y1 * scale_y
            bbox = BBox(
                int(x0 * scale_x * 1000),
                int(box_y0 * 1000),
                int(x1 * scale_x * 1000),
                int(box_y1 * 1000),
                units=scanned.page_units,
                origin=ocr_origin,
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
            page_origin=ocr_origin,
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
            "balance": "800.00",
        },
        {
            "date": "02/01/2026",
            "description": "NEFT-SYNTH CUSTOMER",
            "reference": "SYN000002",
            "credit": "50.00",
            "balance": "850.00",
        },
    ]
    page = _page_a(rows, "900.00", "850.00")
    result = parse_pages([page], input_sha256=SHA, page_count=1)
    assert result.status == "PARSED"
    assert result.rows[0].description == "UPI-DEMO MERCHANT 27 CONTINUATION DETAIL"
    assert result.rows[1].date.isoformat() == "2026-01-02"


def test_multipage_statement_parses_all_rows() -> None:
    page_one = _page_a(
        [
            {
                "date": "01/01/2026",
                "description": "SYNTH ONE",
                "reference": "SYN000001",
                "debit": "100.00",
                "balance": "900.00",
            },
            {
                "date": "02/01/2026",
                "description": "SYNTH TWO",
                "reference": "SYN000002",
                "credit": "50.00",
                "balance": "950.00",
            },
        ],
        "1,000.00",
        "950.00",
        page_number=1,
    )
    page_two = _page_a(
        [
            {
                "date": "03/01/2026",
                "description": "SYNTH THREE",
                "reference": "SYN000003",
                "debit": "25.00",
                "balance": "925.00",
            },
            {
                "date": "04/01/2026",
                "description": "SYNTH FOUR",
                "reference": "SYN000004",
                "credit": "10.00",
                "balance": "935.00",
            },
        ],
        "950.00",
        "935.00",
        page_number=2,
    )
    result = parse_pages([page_one, page_two], input_sha256=SHA, page_count=2)
    assert result.status == "PARSED"
    assert [row.n for row in result.rows] == [1, 2, 3, 4]
    assert [row.sources.date.page for row in result.rows] == [1, 1, 2, 2]
    assert str(result.opening_balance) == "1000.00"
    assert str(result.closing_balance) == "935.00"


def test_row_split_across_pages_raises() -> None:
    page_one = _page_a(
        [
            {
                "date": "01/01/2026",
                "description": "SPLIT",
                "reference": "SYN000001",
                "debit": "100.00",
            }
        ],
        "1,000.00",
        "900.00",
        page_number=1,
    )
    page_two = _page_a(
        [
            {
                "date": "02/01/2026",
                "description": "SYNTH TWO",
                "reference": "SYN000002",
                "credit": "50.00",
                "balance": "850.00",
            }
        ],
        "900.00",
        "850.00",
        page_number=2,
    )
    with pytest.raises(BankParseError):
        parse_pages([page_one, page_two], input_sha256=SHA, page_count=2)


def test_valid_date_without_amount_raises() -> None:
    rows = [
        {
            "date": "01/01/2026",
            "description": "NO AMOUNT",
            "reference": "SYN000001",
        },
        {
            "date": "02/01/2026",
            "description": "SYNTH TWO",
            "reference": "SYN000002",
            "credit": "50.00",
            "balance": "950.00",
        },
    ]
    with pytest.raises(BankParseError):
        parse_pages([_page_a(rows, "1,000.00", "950.00")], input_sha256=SHA, page_count=1)


def test_no_date_narration_line_appends_to_current_row() -> None:
    rows = [
        {
            "date": "01/01/2026",
            "description": "SYNTH ONE",
            "reference": "SYN000001",
            "debit": "100.00",
            "balance": "900.00",
        },
        {"description": "CONTINUED NARRATION", "reference": "SYN000001"},
        {
            "date": "02/01/2026",
            "description": "SYNTH TWO",
            "reference": "SYN000002",
            "credit": "50.00",
            "balance": "950.00",
        },
    ]
    result = parse_pages([_page_a(rows, "1,000.00", "950.00")], input_sha256=SHA, page_count=1)
    assert result.status == "PARSED"
    assert len(result.rows) == 2
    assert result.rows[0].description == "SYNTH ONE CONTINUED NARRATION"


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


def test_damaged_date_with_description_and_reference_but_no_amounts_raises() -> None:
    rows = [
        {"date": "94/02/2026", "description": "SYNTH ONE", "reference": "SYN000001"},
        {
            "date": "02/01/2026",
            "description": "SYNTH TWO",
            "reference": "SYN000002",
            "credit": "50.00",
            "balance": "950.00",
        },
    ]
    with pytest.raises(BankParseError):
        parse_pages([_page_a(rows, "1,000.00", "950.00")], input_sha256=SHA, page_count=1)


def test_no_date_balance_line_between_rows_raises() -> None:
    rows = [
        {
            "date": "01/01/2026",
            "description": "SYNTH ONE",
            "reference": "SYN000001",
            "debit": "100.00",
            "balance": "900.00",
        },
        {"date": "N/A", "description": "NOTE", "reference": "SYN000002", "balance": "999.00"},
        {
            "date": "03/01/2026",
            "description": "SYNTH THREE",
            "reference": "SYN000003",
            "credit": "50.00",
            "balance": "950.00",
        },
    ]
    with pytest.raises(BankParseError):
        parse_pages([_page_a(rows, "1,000.00", "950.00")], input_sha256=SHA, page_count=1)


def test_narration_with_balance_label_and_valid_date_is_a_transaction() -> None:
    rows = [
        {
            "date": "01/01/2026",
            "description": "SYNTH ONE",
            "reference": "SYN000001",
            "debit": "100.00",
            "balance": "900.00",
        },
        {
            "date": "02/01/2026",
            "description": "Closing Balance settlement",
            "reference": "SYN000002",
            "debit": "50.00",
            "balance": "850.00",
        },
        {
            "date": "03/01/2026",
            "description": "SYNTH THREE",
            "reference": "SYN000003",
            "credit": "25.00",
            "balance": "875.00",
        },
    ]
    result = parse_pages([_page_a(rows, "1,000.00", "875.00")], input_sha256=SHA, page_count=1)
    assert result.status == "PARSED"
    assert len(result.rows) == 3
    assert result.rows[1].description == "Closing Balance settlement"
    assert str(result.rows[1].debit) == "50.00"
    assert str(result.rows[1].balance) == "850.00"


def test_no_date_balance_label_with_movement_raises() -> None:
    rows = [
        {
            "date": "01/01/2026",
            "description": "SYNTH ONE",
            "reference": "SYN000001",
            "debit": "100.00",
            "balance": "900.00",
        },
        {
            "description": "Closing Balance settlement",
            "reference": "SYN000002",
            "debit": "50.00",
            "balance": "950.00",
        },
        {
            "date": "03/01/2026",
            "description": "SYNTH THREE",
            "reference": "SYN000003",
            "credit": "25.00",
            "balance": "975.00",
        },
    ]
    with pytest.raises(BankParseError):
        parse_pages([_page_a(rows, "1,000.00", "975.00")], input_sha256=SHA, page_count=1)


def test_transaction_with_opening_balance_narration_is_not_used_as_opening() -> None:
    rows = [
        {
            "date": "01/01/2026",
            "description": "Opening Balance adjustment",
            "reference": "SYN000001",
            "credit": "50.00",
            "balance": "1,050.00",
        },
        {
            "date": "02/01/2026",
            "description": "SYNTH TWO",
            "reference": "SYN000002",
            "debit": "100.00",
            "balance": "950.00",
        },
    ]
    result = parse_pages([_page_a(rows, "1,000.00", "950.00")], input_sha256=SHA, page_count=1)
    assert result.status == "PARSED"
    assert str(result.opening_balance) == "1000.00"
    assert len(result.rows) == 2


def test_parse_pdf_repairs_unresolved_ocr_page_when_engine_available(monkeypatch) -> None:
    import core.bank.parser as parser

    real = parser.extract_pages

    def garbled(*args: object, **kwargs: object) -> object:
        result = real(*args, **kwargs)
        pages = list(result.pages)
        pages[0] = dataclasses.replace(pages[0], decision="OCR", reason_code="garbled_text_layer")
        return dataclasses.replace(result, pages=tuple(pages))

    monkeypatch.setattr(parser, "extract_pages", garbled)
    result = parse_pdf(
        FIXTURES / "layout_a_001.digital.pdf",
        ocr_engine=_ocr_engine(
            FIXTURES / "layout_a_001.digital.pdf", FIXTURES / "layout_a_001.digital.pdf"
        ),
    )
    assert result.status == "PARSED"
    assert len(result.rows) == 24
    page_one_ocr = [row for row in result.rows if row.sources.date.page == 1]
    assert page_one_ocr
    assert all(row.sources.date.origin == "OCR" for row in page_one_ocr)


def test_parse_pdf_wraps_ocr_failure_as_bank_parse_error() -> None:
    with pytest.raises(BankParseError, match="OCR failed on page 1: NOT_INSTALLED"):
        parse_pdf(FIXTURES / "layout_a_001.scanned.pdf", ocr_engine=NullOcrEngine())


def test_parse_pdf_refuses_unresolved_ocr_page_without_engine(monkeypatch) -> None:
    import core.bank.parser as parser

    real = parser.extract_pages

    def garbled(*args: object, **kwargs: object) -> object:
        result = real(*args, **kwargs)
        pages = list(result.pages)
        pages[0] = dataclasses.replace(pages[0], decision="OCR", reason_code="garbled_text_layer")
        return dataclasses.replace(result, pages=tuple(pages))

    monkeypatch.setattr(parser, "extract_pages", garbled)
    with pytest.raises(BankParseError, match="no usable native text and no OCR engine"):
        parse_pdf(FIXTURES / "layout_a_001.digital.pdf")


def test_parse_pdf_rejects_unusable_page_even_with_engine(monkeypatch) -> None:
    import core.bank.parser as parser

    real = parser.extract_pages

    def unusable(*args: object, **kwargs: object) -> object:
        result = real(*args, **kwargs)
        pages = list(result.pages)
        pages[0] = dataclasses.replace(pages[0], decision="UNUSABLE", reason_code="UNUSABLE")
        return dataclasses.replace(result, pages=tuple(pages))

    monkeypatch.setattr(parser, "extract_pages", unusable)
    with pytest.raises(BankParseError, match="page 1 is unusable"):
        parse_pdf(
            FIXTURES / "layout_a_001.digital.pdf",
            ocr_engine=_ocr_engine(
                FIXTURES / "layout_a_001.digital.pdf",
                FIXTURES / "layout_a_001.digital.pdf",
            ),
        )


class _GeometryDriftEngine:
    """Returns a correct-looking OCR result with the wrong page geometry."""

    engine_id = "fake"
    engine_version = "test"

    def __init__(self, inner: FakeOcrEngine) -> None:
        self._inner = inner

    def availability(self) -> str:
        return "INSTALLED"

    def recognise(self, page: OcrPageRef, options: OcrOptions) -> OcrPageResult:
        result = self._inner.recognise(page, options)
        return dataclasses.replace(
            result,
            page_width=result.page_width + 10.0,
            page_height=result.page_height + 10.0,
        )


class _IdentityDriftEngine:
    """Returns a valid OCR result with a different engine identity."""

    engine_id = "drift"
    engine_version = "1"

    def __init__(self, inner: FakeOcrEngine) -> None:
        self._inner = inner

    def availability(self) -> str:
        return "INSTALLED"

    def recognise(self, page: OcrPageRef, options: OcrOptions) -> OcrPageResult:
        result = self._inner.recognise(page, options)
        lines = tuple(
            dataclasses.replace(line, engine_id="wrong", engine_version="1")
            for line in result.lines
        )
        return dataclasses.replace(result, engine_id="wrong", engine_version="1", lines=lines)


def test_parse_pdf_rejects_ocr_result_with_wrong_engine_identity(monkeypatch) -> None:
    import core.bank.parser as parser

    real = parser.extract_pages

    def garbled(*args: object, **kwargs: object) -> object:
        result = real(*args, **kwargs)
        pages = list(result.pages)
        pages[0] = dataclasses.replace(pages[0], decision="OCR", reason_code="garbled_text_layer")
        return dataclasses.replace(result, pages=tuple(pages))

    monkeypatch.setattr(parser, "extract_pages", garbled)
    engine = _IdentityDriftEngine(
        _ocr_engine(
            FIXTURES / "layout_a_001.digital.pdf",
            FIXTURES / "layout_a_001.digital.pdf",
        )
    )
    with pytest.raises(BankParseError, match="MALFORMED"):
        parse_pdf(FIXTURES / "layout_a_001.digital.pdf", ocr_engine=engine)


def test_parse_pdf_rejects_ocr_result_with_wrong_page_geometry(monkeypatch) -> None:
    import core.bank.parser as parser

    real = parser.extract_pages

    def garbled(*args: object, **kwargs: object) -> object:
        result = real(*args, **kwargs)
        pages = list(result.pages)
        pages[0] = dataclasses.replace(pages[0], decision="OCR", reason_code="garbled_text_layer")
        return dataclasses.replace(result, pages=tuple(pages))

    monkeypatch.setattr(parser, "extract_pages", garbled)
    engine = _GeometryDriftEngine(
        _ocr_engine(
            FIXTURES / "layout_a_001.digital.pdf",
            FIXTURES / "layout_a_001.digital.pdf",
        )
    )
    with pytest.raises(BankParseError, match="geometry that does not match"):
        parse_pdf(FIXTURES / "layout_a_001.digital.pdf", ocr_engine=engine)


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
