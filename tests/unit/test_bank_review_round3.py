"""Third review of T-012: nothing may be guessed, merged, or skipped."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

from core.bank.parser import BankParseError, parse_pages, parse_pdf
from core.pdf.models import PageExtraction
from tests.unit.test_bank_statement import SHA, _page_a, _page_b, _word

ROW = {
    "date": "01/04/2026",
    "description": "SYNTH ONE",
    "reference": "SYN000001",
    "debit": "100.00",
    "balance": "900.00",
}
BACK = {
    "date": "02/04/2026",
    "description": "SYNTH BACK",
    "reference": "SYN000002",
    "credit": "100.00",
    "balance": "1,000.00",
}
CELLS = ((43, "01/04/2026"), (258, "SYN000001"), (356, "100.00"), (516, "900.00"))


def _pdf(
    path: Path,
    *,
    narration: str = "SYNTH ONE",
    reference: str = "SYN000001",
    below: tuple[tuple[float, float, str], ...] = (),
    page_two: tuple[tuple[float, float, str], ...] = (),
) -> Path:
    """A one-row layout A statement; ``below`` adds (x, points under the row, text)."""

    canvas = pytest.importorskip("reportlab.pdfgen.canvas")
    pdf = canvas.Canvas(str(path), pagesize=(595.0, 842.0))
    pdf.setFont("Helvetica", 8)

    def draw(x: float, y: float, text: str) -> None:
        pdf.drawString(x, y, text)

    def header(y: float) -> None:
        for x, text in ((43, "Date"), (103, "Narration"), (258, "Chq/Ref"), (521, "Balance")):
            draw(x, y, text)

    draw(40, 759, "Northwind Example Bank (fictional)")
    header(679)
    draw(103, 664, "Opening Balance")
    draw(426, 664, "1,000.00")
    for x, text in ((43, "01/04/2026"), (356, "100.00"), (516, "900.00")):
        draw(x, 650, text)
    if reference:
        draw(258, 650, reference)
    draw(103, 650, narration)
    for x, drop, text in below:
        draw(x, 650 - drop, text)
    if page_two:
        pdf.showPage()
        pdf.setFont("Helvetica", 8)
        draw(40, 759, "Northwind Example Bank (fictional)")
        for x, y, text in page_two:
            draw(x, y, text)
        header(679)
        for x, text in (
            (43, "02/04/2026"),
            (103, "SYNTH TWO"),
            (258, "SYN000002"),
            (431, "50.00"),
            (516, "950.00"),
        ):
            draw(x, 650, text)
    draw(103, 600, "Closing Balance")
    draw(516, 600, "950.00" if page_two else "900.00")
    pdf.save()
    return path


def _parse(*pages: PageExtraction):
    return parse_pages(list(pages), input_sha256=SHA, page_count=len(pages))


def _plus(page: PageExtraction, *words) -> PageExtraction:
    return dataclasses.replace(page, words=page.words + words)


def _one(**changes: str) -> PageExtraction:
    return _page_a([{**ROW, **changes}], "1,000.00", "900.00")


@pytest.mark.parametrize("reference", ["", "R1"])
def test_narration_running_into_the_reference_column_is_refused(
    tmp_path: Path, reference: str
) -> None:
    long = "NEFT SYNTHETIC CUSTOMER PAYMENT FOR April rent"
    with pytest.raises(BankParseError):
        parse_pdf(_pdf(tmp_path / "s.pdf", narration=long, reference=reference))


def test_wrapped_reference_is_refused(tmp_path: Path) -> None:
    pdf = _pdf(tmp_path / "s.pdf", reference="UTR12345", below=((258, 10, "6789"),))
    with pytest.raises(BankParseError):
        parse_pdf(pdf)


@pytest.mark.parametrize("second", ["Ref: April rent", "Ref WRONG999"])
def test_second_reference_line_is_refused(second: str) -> None:
    row = {**ROW, "reference": "SYN000001", "date": "01-Apr-2026"}
    page = _page_b([row], "1,000.00", "900.00")
    last = max(w.bbox.y0 for w in page.words) / 1000
    with pytest.raises(BankParseError):
        _parse(_plus(page, _word(second, 112, last + 9, size=7)))


@pytest.mark.parametrize(
    "note",
    ["Continued on next page", "This is a computer generated statement and needs no signature"],
)
def test_footer_note_does_not_join_the_narration(tmp_path: Path, note: str) -> None:
    result = parse_pdf(_pdf(tmp_path / "s.pdf", below=((103, 14, note),)))
    assert result.rows[0].description == "SYNTH ONE"


def test_unknown_text_well_below_a_row_is_refused(tmp_path: Path) -> None:
    with pytest.raises(BankParseError):
        parse_pdf(_pdf(tmp_path / "s.pdf", below=((103, 30, "SYNTH LOOSE TEXT"),)))


@pytest.mark.parametrize("y", [158, 260])
def test_unreadable_date_and_amount_outside_the_table_is_refused(y: int) -> None:
    damaged = (_word("01.04.2026", 43, y), _word("5O.00", 356, y))
    with pytest.raises(BankParseError):
        _parse(_plus(_one(), *damaged))


def test_repeated_page_is_refused() -> None:
    rows = [ROW, {**BACK, "date": ROW["date"]}]
    first = _page_a(rows, "1,000.00", "1,000.00")
    second = _page_a(rows, "1,000.00", "1,000.00", page_number=2)
    with pytest.raises(BankParseError):
        _parse(first, second)


@pytest.mark.parametrize(
    ("label", "amount", "y"),
    [("Opening Balance", "2,000.00", 172), ("Closing Balance", "800.00", 182)],
)
def test_conflicting_balance_lines_are_refused(label: str, amount: str, y: int) -> None:
    extra = (_word(label, 103, y), _word(amount, 552, y, align="r"))
    with pytest.raises(BankParseError):
        _parse(_plus(_one(), *extra))


def test_date_outside_the_printed_period_is_refused() -> None:
    period = _word("Statement Period: 01/04/2026 to 30/04/2026", 300, 60)
    with pytest.raises(BankParseError):
        _parse(_plus(_one(date="02/04/2062"), period))


def test_address_under_the_bank_name_on_page_two_parses(tmp_path: Path) -> None:
    pdf = _pdf(tmp_path / "s.pdf", page_two=((103, 744, "12 Synthetic Road, Test City"),))
    assert len(parse_pdf(pdf).rows) == 2


def test_registered_office_footer_parses(tmp_path: Path) -> None:
    footer = (103, 620, "Registered Office: Synthetic Tower")
    page_two = ((103, 744, "Account Statement"),)
    pdf = _pdf(tmp_path / "s.pdf", below=(footer,), page_two=page_two)
    assert len(parse_pdf(pdf).rows) == 2


def test_reference_with_a_grouped_number_is_accepted() -> None:
    row = {**ROW, "reference": "INV 1,234", "date": "01-Apr-2026"}
    assert _parse(_page_b([row], "1,000.00", "900.00")).rows[0].reference == "INV 1,234"


def test_longer_label_does_not_replace_the_closing_balance() -> None:
    extra = (
        _word("Closing Balance of linked FD", 103, 250),
        _word("5,000.00", 552, 250, align="r"),
    )
    assert str(_parse(_plus(_one(), *extra)).closing_balance) == "900.00"


def test_wrong_carry_forward_line_is_refused() -> None:
    carry = (_word("Carried forward", 103, 197), _word("123.00", 552, 197, align="r"))
    with pytest.raises(BankParseError):
        _parse(_plus(_one(), *carry))
