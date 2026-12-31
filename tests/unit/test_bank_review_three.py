"""Repeated charges, balance provenance and lookalike header/note words."""

from __future__ import annotations

import dataclasses

import pytest

from core.bank.parser import BankParseError, parse_pages
from core.pdf.models import PageExtraction
from tests.unit.test_bank_statement import SHA, _page_a, _word


def _row(description: str, debit: str, balance: str, reference: str = "SYN000001") -> dict:
    return {
        "date": "01/01/2026",
        "description": description,
        "reference": reference,
        "debit": debit,
        "balance": balance,
    }


def _parse(page: PageExtraction):
    return parse_pages([page], input_sha256=SHA, page_count=1)


@pytest.mark.parametrize(("second", "balance"), [("9.00", "982.00"), ("20.00", "971.00")])
def test_repeated_charges_that_chain_are_accepted(second: str, balance: str) -> None:
    rows = [
        _row("SYNTH CHARGE", "9.00", "991.00"),
        _row("SYNTH CHARGE", second, balance, reference="SYN000002"),
    ]

    result = _parse(_page_a(rows, "1,000.00", balance))

    assert len(result.rows) == 2


def test_balance_sources_are_the_footer_lines_not_a_narration() -> None:
    rows = [_row("Closing Balance fee", "100.00", "900.00")]
    page = _page_a(rows, "1,000.00", "900.00")

    result = _parse(page)

    words = {word.text: word.source for word in page.words}
    footer = next(w for w in page.words if w.text == "Closing Balance")
    footer_amount = [w for w in page.words if w.bbox.y0 == footer.bbox.y0][-1]
    assert result.closing_source is footer_amount.source
    assert result.opening_source is words["1,000.00"]


def _with_orphan(description: str) -> PageExtraction:
    """One good row, then a damaged line 70pt below it, above the closing balance."""

    page = _page_a([_row("SYNTH ONE", "100.00", "900.00")], "1,000.00", "900.00")
    moved = tuple(
        dataclasses.replace(
            word,
            bbox=dataclasses.replace(
                word.bbox, y0=word.bbox.y0 + 150_000, y1=word.bbox.y1 + 150_000
            ),
        )
        if word.bbox.y0 >= 200_000
        else word
        for word in page.words
    )
    orphan = (_word(description, 103, 264), _word("SYN000077", 258, 264))
    return dataclasses.replace(page, words=moved + orphan)


@pytest.mark.parametrize(
    "description",
    [
        "UPI*SYNTH",
        "SYNTH PAGE LOAD",
        "Page Synthetic Stores",
        "UPI-UPDATE",
        "SYNTH CUSTOMER: A",
        "PERIOD 01/01/2026 TO 31/01/2026",
        "SYNTH NOTE: A",
    ],
)
def test_damaged_line_with_lookalike_words_is_refused(description: str) -> None:
    with pytest.raises(BankParseError):
        _parse(_with_orphan(description))


def test_the_same_charge_repeated_under_one_reference_is_accepted() -> None:
    rows = [_row("SYNTH CHARGE", "9.00", "991.00"), _row("SYNTH CHARGE", "9.00", "982.00")]

    result = _parse(_page_a(rows, "1,000.00", "982.00"))

    assert [str(row.balance) for row in result.rows] == ["991.00", "982.00"]
