"""Synthetic regression tests for the T-012 findings in the owner brief.

Each test describes one reported failure. They are written before the parser fixes
and must fail on the unfixed code.
"""

from __future__ import annotations

import dataclasses
import hashlib
from pathlib import Path

import pytest

from core.bank.parser import BankParseError, parse_pages, parse_pdf
from core.ocr.models import OcrLine, OcrPageResult
from core.pdf.models import PageExtraction
from tests.unit.test_bank_statement import SHA, _page_a, _page_b


def test_closing_balance_narration_after_footer_does_not_override_closing() -> None:
    page = _page_a(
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
        post_closing=[
            {"description": "Closing Balance", "reference": "SYNPOST", "balance": "900.00"},
        ],
    )

    result = parse_pages([page], input_sha256=SHA, page_count=1)

    assert result.status == "PARSED"
    assert len(result.rows) == 2
    assert str(result.closing_balance) == "950.00"


def test_refund_narration_does_not_override_layout_b_reference() -> None:
    page = _page_b(
        [
            {
                "date": "01-Sep-2026",
                "description": "SYNTH ONE",
                "reference": "SYN000001",
                "debit": "100.00",
                "balance": "900.00",
                "continuation": "Refund fee",
            },
            {
                "date": "02-Sep-2026",
                "description": "SYNTH TWO",
                "reference": "SYN000002",
                "credit": "50.00",
                "balance": "950.00",
            },
        ],
        "1,000.00",
        "950.00",
    )

    result = parse_pages([page], input_sha256=SHA, page_count=1)

    assert result.status == "PARSED"
    assert result.rows[0].reference == "SYN000001"
    assert "Refund fee" in result.rows[0].description


def test_ref_line_with_embedded_amount_raises_instead_of_silent_ignore() -> None:
    page = _page_b(
        [
            {
                "date": "01-Sep-2026",
                "description": "SYNTH ONE",
                "reference": "SYN000001",
                "debit": "100.00",
                "balance": "900.00",
                "continuation": "Ref fee 10.00",
            },
            {
                "date": "02-Sep-2026",
                "description": "SYNTH TWO",
                "reference": "SYN000002",
                "credit": "50.00",
                "balance": "950.00",
            },
        ],
        "1,000.00",
        "950.00",
    )

    with pytest.raises(BankParseError, match="reference|amount|Ref"):
        parse_pages([page], input_sha256=SHA, page_count=1)


def test_damaged_row_terminal_gap_does_not_vanish() -> None:
    page = _page_a(
        [
            {
                "date": "01/01/2026",
                "description": "SYNTH ONE",
                "reference": "SYN000001",
                "debit": "100.00",
                "balance": "900.00",
            },
            {
                "date": "x",
                "description": "DAMAGED",
                "reference": "SYN000002",
                "debit": "not-an-amount",
                "gap_before": 60,
            },
            {
                "date": "03/01/2026",
                "description": "SYNTH THREE",
                "reference": "SYN000003",
                "credit": "50.00",
                "balance": "950.00",
            },
        ],
        "1,000.00",
        "950.00",
    )

    with pytest.raises(BankParseError):
        parse_pages([page], input_sha256=SHA, page_count=1)


def test_row_without_balance_raises_even_with_a_gap() -> None:
    page = _page_a(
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
                "description": "DAMAGED",
                "reference": "SYN000002",
                "debit": "10.00",
                "gap_before": 60,
            },
            {
                "date": "03/01/2026",
                "description": "SYNTH THREE",
                "reference": "SYN000003",
                "credit": "50.00",
                "balance": "950.00",
            },
        ],
        "1,000.00",
        "950.00",
    )

    with pytest.raises(BankParseError, match="balance"):
        parse_pages([page], input_sha256=SHA, page_count=1)


def test_page_break_continuation_does_not_truncate_row() -> None:
    page_one = _page_a(
        [
            {
                "date": "01/01/2026",
                "description": "SYNTH ONE",
                "reference": "SYN000001",
                "debit": "100.00",
                "balance": "900.00",
            }
        ],
        "1,000.00",
        "900.00",
        page_number=1,
    )
    page_two = _page_a(
        [
            {"date": "", "description": "CONTINUED DETAIL", "reference": "SYN000001"},
            {
                "date": "02/01/2026",
                "description": "SYNTH TWO",
                "reference": "SYN000002",
                "credit": "50.00",
                "balance": "950.00",
            },
        ],
        "900.00",
        "950.00",
        page_number=2,
    )

    with pytest.raises(BankParseError, match="page|continu|split"):
        parse_pages([page_one, page_two], input_sha256=SHA, page_count=2)


def test_carried_forward_narration_with_balance_does_not_truncate_row() -> None:
    page = _page_a(
        [
            {
                "date": "01/01/2026",
                "description": "SYNTH ONE",
                "reference": "SYN000001",
                "debit": "100.00",
                "balance": "900.00",
                "continuation": "Carried forward",
                "continuation_balance": "900.00",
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
    )

    result = parse_pages([page], input_sha256=SHA, page_count=1)

    assert result.status == "PARSED"
    assert len(result.rows) == 2
    assert result.rows[0].description == "SYNTH ONE Carried forward"
    assert str(result.rows[0].balance) == "900.00"


def test_negative_debit_raises() -> None:
    page = _page_a(
        [
            {
                "date": "01/01/2026",
                "description": "SYNTH ONE",
                "reference": "SYN000001",
                "debit": "-100.00",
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
    )

    with pytest.raises(BankParseError, match="debit|negative|amount"):
        parse_pages([page], input_sha256=SHA, page_count=1)


def test_text_outside_template_columns_raises() -> None:
    page = _page_a(
        [
            {
                "date": "01/01/2026",
                "description": "SYNTH ONE",
                "reference": "SYN000001",
                "debit": "100.00",
                "balance": "900.00",
                "outside": "OUTSIDE",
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
    )

    with pytest.raises(BankParseError, match="column|outside"):
        parse_pages([page], input_sha256=SHA, page_count=1)


def test_bank_name_only_in_narration_is_not_a_layout_header() -> None:
    page = _page_a(
        [
            {
                "date": "01/01/2026",
                "description": "Northwind Example Bank (fictional) SYNTH ONE",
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
        include_header_bank=False,
    )

    result = parse_pages([page], input_sha256=SHA, page_count=1)

    assert result.status == "UNKNOWN_LAYOUT"
    assert result.rows == ()


def test_balance_chain_break_raises() -> None:
    page = _page_a(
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
                "balance": "900.00",  # should be 950.00
            },
        ],
        "1,000.00",
        "900.00",
    )

    with pytest.raises(BankParseError, match="chain|balance"):
        parse_pages([page], input_sha256=SHA, page_count=1)


def test_printed_totals_mismatch_raises() -> None:
    page = _page_b(
        [
            {
                "date": "01-Sep-2026",
                "description": "SYNTH ONE",
                "reference": "SYN000001",
                "debit": "100.00",
                "balance": "900.00",
            },
            {
                "date": "02-Sep-2026",
                "description": "SYNTH TWO",
                "reference": "SYN000002",
                "credit": "50.00",
                "balance": "950.00",
            },
        ],
        "1,000.00",
        "950.00",
        total_debits="999.00",
        total_credits="50.00",
    )

    with pytest.raises(BankParseError, match="total|printed"):
        parse_pages([page], input_sha256=SHA, page_count=1)


def _ocr_result_from_page(page: PageExtraction, page_number: int) -> OcrPageResult:
    lines = tuple(
        OcrLine(
            text=word.text,
            bbox=word.bbox,
            confidence=0.99,
            origin="OCR",
            engine_id="fake",
            engine_version="test",
        )
        for word in page.words
    )
    return OcrPageResult(
        page_number=page_number,
        page_width=page.page_width,
        page_height=page.page_height,
        page_units=page.page_units,
        page_origin="pdf" if page.page_units == "points" else "image",
        lines=lines,
        text=page.text,
        engine_id="fake",
        engine_version="test",
    )


def _write_two_page_layout_a_pdf(path: Path) -> None:
    pytest.importorskip("reportlab.pdfgen")
    from reportlab.pdfgen import canvas

    document = canvas.Canvas(str(path), pagesize=(595.276, 841.89))

    def draw_page(rows: list[dict[str, str]], opening: str, closing: str) -> None:
        document.drawString(40, 802, "Northwind Example Bank (fictional)")
        document.drawString(40, 760, "Date")
        document.drawString(112, 760, "Narration")
        document.drawString(258, 760, "Chq/Ref No.")
        document.drawRightString(392, 760, "Withdrawal")
        document.drawRightString(462, 760, "Deposit")
        document.drawRightString(552, 760, "Balance")
        document.drawString(103, 700, "Opening Balance")
        document.drawRightString(462, 700, opening)
        for index, row in enumerate(rows):
            y = 640 - index * 14
            if row.get("date"):
                document.drawString(43, y, row["date"])
            document.drawString(120, y, row["description"])
            document.drawString(270, y, row["reference"])
            if row.get("debit"):
                document.drawRightString(392, y, row["debit"])
            if row.get("credit"):
                document.drawRightString(462, y, row["credit"])
            if row.get("balance"):
                document.drawRightString(552, y, row["balance"])
        document.drawString(103, 580, "Closing Balance")
        document.drawRightString(552, 580, closing)
        document.showPage()

    draw_page(
        [
            {
                "date": "27/02/2026",
                "description": "PAGE ONE",
                "reference": "SYN000001",
                "debit": "100.00",
                "balance": "900.00",
            }
        ],
        "1,000.00",
        "900.00",
    )
    draw_page(
        [
            {
                "date": "01/03/2026",
                "description": "PAGE TWO",
                "reference": "SYN000002",
                "credit": "50.00",
                "balance": "950.00",
            }
        ],
        "900.00",
        "950.00",
    )
    document.save()


def _native_two_page(pdf: Path):
    import core.bank.parser as parser

    data = pdf.read_bytes()
    return parser.extract_pages(
        pdf,
        input_sha256=hashlib.sha256(data).hexdigest(),
        expected_page_count=2,
        input_size=len(data),
    )


class _DuplicateOcrEngine:
    engine_id = "fake"
    engine_version = "test"

    def __init__(self, page_one: OcrPageResult) -> None:
        self._page_one = page_one
        self._duplicate = dataclasses.replace(page_one, page_number=2)

    def availability(self) -> str:
        return "INSTALLED"

    def recognise(self, page: object, options: object) -> OcrPageResult:
        if page.page_number == 1:  # type: ignore[attr-defined]
            return self._page_one
        return self._duplicate


class _BoomOcrEngine:
    engine_id = "boom"
    engine_version = "1"

    def __init__(self, page_one: OcrPageResult) -> None:
        self._page_one = page_one

    def availability(self) -> str:
        return "INSTALLED"

    def recognise(self, page: object, options: object) -> OcrPageResult:
        if page.page_number == 2:  # type: ignore[attr-defined]
            raise RuntimeError("engine exploded")
        return self._page_one


def _mark_page_two_ocr(monkeypatch, pdf: Path) -> None:
    import core.bank.parser as parser

    real = parser.extract_pages

    def garbled(*args: object, **kwargs: object) -> object:
        result = real(*args, **kwargs)
        pages = list(result.pages)
        pages[1] = dataclasses.replace(pages[1], decision="OCR", reason_code="garbled_text_layer")
        return dataclasses.replace(result, pages=tuple(pages))

    monkeypatch.setattr(parser, "extract_pages", garbled)


def test_parse_pdf_rejects_ocr_result_for_wrong_page(monkeypatch, tmp_path: Path) -> None:
    pdf = tmp_path / "two_page_layout_a.pdf"
    _write_two_page_layout_a_pdf(pdf)
    native = _native_two_page(pdf)
    page_one = _ocr_result_from_page(native.pages[0], 1)
    _mark_page_two_ocr(monkeypatch, pdf)

    with pytest.raises(BankParseError, match="balance|OCR"):
        parse_pdf(pdf, ocr_engine=_DuplicateOcrEngine(page_one))


def test_parse_pdf_wraps_non_ocr_engine_error(monkeypatch, tmp_path: Path) -> None:
    pdf = tmp_path / "two_page_layout_a.pdf"
    _write_two_page_layout_a_pdf(pdf)
    native = _native_two_page(pdf)
    page_one = _ocr_result_from_page(native.pages[0], 1)
    _mark_page_two_ocr(monkeypatch, pdf)

    with pytest.raises(BankParseError, match="OCR failed"):
        parse_pdf(pdf, ocr_engine=_BoomOcrEngine(page_one))


def test_reversal_with_the_same_identity_is_accepted() -> None:
    """A charge and its reversal can share date, narration and reference."""

    page_one = _page_a(
        [
            {
                "date": "01/01/2026",
                "description": "SYNTH ONE",
                "reference": "SYN000001",
                "debit": "100.00",
                "balance": "900.00",
            }
        ],
        "1,000.00",
        "900.00",
        page_number=1,
    )
    page_two = _page_a(
        [
            {
                "date": "01/01/2026",
                "description": "SYNTH ONE",
                "reference": "SYN000001",
                "credit": "100.00",
                "balance": "1000.00",
            }
        ],
        "900.00",
        "1000.00",
        page_number=2,
    )

    result = parse_pages([page_one, page_two], input_sha256=SHA, page_count=2)

    assert [str(row.balance) for row in result.rows] == ["900.00", "1000.00"]


def test_outside_date_line_without_in_column_evidence_raises() -> None:
    page = _page_a(
        [
            {
                "date": "01/01/2026",
                "description": "SYNTH ONE",
                "reference": "SYN000001",
                "debit": "100.00",
                "balance": "900.00",
            },
            {
                "date": "",
                "description": "",
                "reference": "",
                "outside": "02/01/2026",
            },
            {
                "date": "03/01/2026",
                "description": "SYNTH THREE",
                "reference": "SYN000003",
                "credit": "50.00",
                "balance": "950.00",
            },
        ],
        "1,000.00",
        "950.00",
        page_width=700,
    )

    with pytest.raises(BankParseError, match="outside"):
        parse_pages([page], input_sha256=SHA, page_count=1)


@pytest.mark.parametrize("narration", ["Total debits memo", "TOTAL CREDITS RECEIVED"])
def test_printed_totals_scan_ignores_transaction_narration(narration: str) -> None:
    page = _page_b(
        [
            {
                "date": "01-Sep-2026",
                "description": "SYNTH ONE",
                "reference": "SYN000001",
                "debit": "100.00",
                "balance": "900.00",
            },
            {
                "date": "02-Sep-2026",
                "description": narration,
                "reference": "SYN000002",
                "credit": "50.00",
                "balance": "950.00",
            },
        ],
        "1,000.00",
        "950.00",
    )

    result = parse_pages([page], input_sha256=SHA, page_count=1)

    assert result.status == "PARSED"
    assert len(result.rows) == 2


@pytest.mark.parametrize(
    ("continuation", "expected"),
    [
        ("Ref-ABC123", "ABC123"),
        ("Ref.done", "done"),
        ("Ref ABC 123", "ABC 123"),
        ("Ref ABC123 salary", "ABC123 salary"),
    ],
)
def test_reference_continuation_delimiters_and_multi_word(continuation: str, expected: str) -> None:
    page = _page_b(
        [
            {
                "date": "01-Sep-2026",
                "description": "SYNTH ONE",
                "reference": "SYN000001",
                "debit": "100.00",
                "balance": "900.00",
            }
        ],
        "1,000.00",
        "900.00",
    )
    # The case under test is the row's only "Ref" line.
    words = tuple(
        dataclasses.replace(w, text=continuation) if w.text == "Ref SYN000001" else w
        for w in page.words
    )
    page = dataclasses.replace(page, words=words)

    result = parse_pages([page], input_sha256=SHA, page_count=1)

    assert result.status == "PARSED"
    assert result.rows[0].reference == expected


def test_first_row_malformed_date_with_reference_raises() -> None:
    page = _page_a(
        [
            {
                "date": "x",
                "description": "DAMAGED FIRST",
                "reference": "SYN000002",
            },
            {
                "date": "02/01/2026",
                "description": "SYNTH TWO",
                "reference": "SYN000003",
                "credit": "50.00",
                "balance": "1,050.00",
            },
        ],
        "1,000.00",
        "1,050.00",
    )

    with pytest.raises(BankParseError, match="unreadable date"):
        parse_pages([page], input_sha256=SHA, page_count=1)


def test_page_two_carry_forward_balance_mismatch_raises() -> None:
    page_one = _page_a(
        [
            {
                "date": "01/01/2026",
                "description": "SYNTH ONE",
                "reference": "SYN000001",
                "debit": "100.00",
                "balance": "900.00",
            }
        ],
        "1,000.00",
        "900.00",
        page_number=1,
    )
    page_two = _page_a(
        [
            {
                "date": "",
                "description": "Carried forward",
                "reference": "",
                "balance": "940.00",
            },
            {
                "date": "02/01/2026",
                "description": "SYNTH TWO",
                "reference": "SYN000002",
                "credit": "50.00",
                "balance": "950.00",
            },
        ],
        "900.00",
        "950.00",
        page_number=2,
    )

    with pytest.raises(BankParseError, match="carry-forward|differs"):
        parse_pages([page_one, page_two], input_sha256=SHA, page_count=2)


@pytest.mark.parametrize(
    "header",
    [
        "A/c SYN-ACC-7001-FAKE",
        "01/01/2026 - 31/01/2026",
    ],
)
def test_page_two_account_and_period_headers_parse(header: str) -> None:
    page_one = _page_a(
        [
            {
                "date": "01/01/2026",
                "description": "SYNTH ONE",
                "reference": "SYN000001",
                "debit": "100.00",
                "balance": "900.00",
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
                "balance": "950.00",
            }
        ],
        "900.00",
        "950.00",
        page_number=2,
        pre_header=[header],
    )

    result = parse_pages([page_one, page_two], input_sha256=SHA, page_count=2)

    assert result.status == "PARSED"
    assert len(result.rows) == 2


@pytest.mark.parametrize(
    ("page1_description", "page2_description", "page2_debit", "page2_balance", "page2_closing"),
    [
        ("SYNTH ONE", "SYNTH  ONE", None, "950.00", "950.00"),
        ("SYNTH-ONE", "SYNTH–ONE", "50.00", "850.00", "850.00"),
        ("SYNTH ONE", "synth one", None, "950.00", "950.00"),
    ],
)
def test_duplicate_identity_variants_raise(
    page1_description: str,
    page2_description: str,
    page2_debit: str | None,
    page2_balance: str,
    page2_closing: str,
) -> None:
    page1 = _page_a(
        [
            {
                "date": "01/01/2026",
                "description": page1_description,
                "reference": "SYN000001",
                "debit": "100.00",
                "balance": "900.00",
            },
        ],
        "1,000.00",
        "900.00",
        page_number=1,
    )
    row2: dict[str, str] = {
        "date": "01/01/2026",
        "description": page2_description,
        "reference": "SYN000001",
    }
    if page2_debit is None:
        row2["credit"] = "50.00"
    else:
        row2["debit"] = page2_debit
    row2["balance"] = page2_balance
    page2 = _page_a(
        [row2],
        "900.00",
        page2_closing,
        page_number=2,
    )
    with pytest.raises(BankParseError, match="duplicate|identity"):
        parse_pages([page1, page2], input_sha256=SHA, page_count=2)


def test_duplicate_identity_different_date_parses() -> None:
    page1 = _page_a(
        [
            {
                "date": "01/01/2026",
                "description": "SYNTH ONE",
                "reference": "SYN000001",
                "debit": "100.00",
                "balance": "900.00",
            },
        ],
        "1,000.00",
        "900.00",
        page_number=1,
    )
    page2 = _page_a(
        [
            {
                "date": "02/01/2026",
                "description": "SYNTH ONE",
                "reference": "SYN000001",
                "credit": "50.00",
                "balance": "950.00",
            },
        ],
        "900.00",
        "950.00",
        page_number=2,
    )
    result = parse_pages([page1, page2], input_sha256=SHA, page_count=2)
    assert result.status == "PARSED"
    assert len(result.rows) == 2


@pytest.mark.parametrize(
    ("page1_debits", "page1_credits"),
    [
        ("100.00", "50.00"),
        ("100.00", "0.00"),
    ],
)
def test_multipage_printed_totals_accepts_grand_or_sum(
    page1_debits: str,
    page1_credits: str,
) -> None:
    page1 = _page_b(
        [
            {
                "date": "01-Sep-2026",
                "description": "SYNTH ONE",
                "reference": "SYN000001",
                "debit": "100.00",
                "balance": "900.00",
            },
        ],
        "1,000.00",
        "900.00",
        total_debits=page1_debits,
        total_credits=page1_credits,
        page_number=1,
    )
    page2 = _page_b(
        [
            {
                "date": "02-Sep-2026",
                "description": "SYNTH TWO",
                "reference": "SYN000002",
                "credit": "50.00",
                "balance": "950.00",
            },
        ],
        "900.00",
        "950.00",
        total_debits="0.00",
        total_credits="50.00",
        page_number=2,
    )
    result = parse_pages([page1, page2], input_sha256=SHA, page_count=2)
    assert result.status == "PARSED"
    assert len(result.rows) == 2


@pytest.mark.parametrize(
    "header",
    ["Account: 1234567890", "Acct No: 1234567890", "Account 1234567890"],
)
def test_page_two_account_headers_parse(header: str) -> None:
    page1 = _page_a(
        [
            {
                "date": "01/01/2026",
                "description": "SYNTH ONE",
                "reference": "SYN000001",
                "debit": "100.00",
                "balance": "900.00",
            },
        ],
        "1,000.00",
        "900.00",
        page_number=1,
    )
    page2 = _page_a(
        [
            {
                "date": "02/01/2026",
                "description": "SYNTH TWO",
                "reference": "SYN000002",
                "credit": "50.00",
                "balance": "950.00",
            },
        ],
        "900.00",
        "950.00",
        page_number=2,
        pre_header=[header],
    )
    result = parse_pages([page1, page2], input_sha256=SHA, page_count=2)
    assert result.status == "PARSED"
    assert len(result.rows) == 2


@pytest.mark.parametrize(
    "carry_balance",
    [None, "900.00"],
)
def test_page_two_bare_or_valued_carry_header_parses(carry_balance: str | None) -> None:
    carry: dict[str, str] = {
        "date": "",
        "description": "Carried forward",
        "reference": "",
    }
    if carry_balance is not None:
        carry["balance"] = carry_balance
    page1 = _page_a(
        [
            {
                "date": "01/01/2026",
                "description": "SYNTH ONE",
                "reference": "SYN000001",
                "debit": "100.00",
                "balance": "900.00",
            },
        ],
        "1,000.00",
        "900.00",
        page_number=1,
    )
    page2 = _page_a(
        [
            carry,
            {
                "date": "02/01/2026",
                "description": "SYNTH TWO",
                "reference": "SYN000002",
                "credit": "50.00",
                "balance": "950.00",
            },
        ],
        "900.00",
        "950.00",
        page_number=2,
    )
    result = parse_pages([page1, page2], input_sha256=SHA, page_count=2)
    assert result.status == "PARSED"
    assert len(result.rows) == 2


def test_first_row_malformed_date_with_description_only_raises() -> None:
    page = _page_a(
        [
            {
                "date": "x",
                "description": "DAMAGED FIRST",
            },
            {
                "date": "02/01/2026",
                "description": "SYNTH TWO",
                "reference": "SYN000003",
                "credit": "50.00",
                "balance": "1,050.00",
            },
        ],
        "1,000.00",
        "1,050.00",
    )
    with pytest.raises(BankParseError, match="unreadable date"):
        parse_pages([page], input_sha256=SHA, page_count=1)
