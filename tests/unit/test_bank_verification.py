"""T-013 bank-statement verification: fault injection, clean cases and provenance."""

from __future__ import annotations

import dataclasses
from datetime import date
from decimal import Decimal
from typing import Literal

import pytest

from core.bank.models import BankRow, BankRowSources, ParseResult
from core.bank.parser import BankParseError, parse_pages
from core.bank.verification import (
    _RULE_DATE_ORDER,
    _RULE_DATE_RANGE,
    _RULE_DEBIT_CREDIT_BOTH,
    _RULE_DUPLICATE_ROWS,
    _RULE_MISSING_PAGES,
    _RULE_RUNNING_BALANCE,
    _RULE_STATEMENT_IDENTITY,
    Finding,
    verify_multi_file,
    verify_parse_result,
)
from core.pdf.models import SourceRef
from tests.unit.test_bank_statement import SHA, _page_a

ONE = Decimal("1000.00")
NINETY_NINE = Decimal("900.00")
ONE_HUNDRED = Decimal("100.00")


def _row(
    n: int,
    day: date,
    description: str,
    reference: str,
    *,
    debit: Decimal | None = None,
    credit: Decimal | None = None,
    balance: Decimal,
    page: int = 1,
    origin: Literal["NATIVE", "OCR"] = "NATIVE",
) -> BankRow:
    source = SourceRef(SHA, page, origin, "fake", "1")
    return BankRow(
        n=n,
        date=day,
        description=description,
        reference=reference,
        debit=debit,
        credit=credit,
        balance=balance,
        page=page,
        sources=BankRowSources(
            date=source,
            description=source,
            reference=source,
            debit=source if debit is not None else None,
            credit=source if credit is not None else None,
            balance=source,
        ),
    )


def _result(
    rows: tuple[BankRow, ...],
    opening: Decimal = ONE,
    closing: Decimal = ONE,
    *,
    page_count: int = 1,
) -> ParseResult:
    source = SourceRef(SHA, 1, "NATIVE", "fake", "1")
    return ParseResult(
        status="PARSED",
        input_sha256=SHA,
        page_count=page_count,
        layout_id="layout_a",
        bank_name="Synthetic Example Bank",
        opening_balance=opening,
        closing_balance=closing,
        opening_source=source,
        closing_source=source,
        rows=rows,
    )


def _clean() -> ParseResult:
    return _result(
        (
            _row(
                1,
                date(2026, 4, 1),
                "SYNTH ONE",
                "SYN000001",
                debit=ONE_HUNDRED,
                balance=NINETY_NINE,
            ),
            _row(
                2,
                date(2026, 4, 2),
                "SYNTH BACK",
                "SYN000002",
                credit=ONE_HUNDRED,
                balance=ONE,
            ),
        )
    )


def _clean_multi() -> ParseResult:
    return _result(
        (
            _row(
                1,
                date(2026, 4, 1),
                "SYNTH ONE",
                "SYN000001",
                debit=ONE_HUNDRED,
                balance=NINETY_NINE,
                page=1,
            ),
            _row(
                2,
                date(2026, 4, 2),
                "SYNTH BACK",
                "SYN000002",
                credit=ONE_HUNDRED,
                balance=ONE,
                page=2,
            ),
        ),
        page_count=2,
    )


def _clean_reversal() -> ParseResult:
    return _result(
        (
            _row(
                1,
                date(2026, 4, 1),
                "SYNTH REVERSAL",
                "SYN000001",
                debit=ONE_HUNDRED,
                balance=NINETY_NINE,
            ),
            _row(
                2,
                date(2026, 4, 2),
                "SYNTH REVERSAL",
                "SYN000001",
                credit=ONE_HUNDRED,
                balance=ONE,
            ),
        )
    )


def _with_rows(result: ParseResult, rows: tuple[BankRow, ...]) -> ParseResult:
    return dataclasses.replace(result, rows=rows)


def _clean_rows() -> tuple[BankRow, ...]:
    return _clean().rows


PAGE_ROW_ONE = {
    "date": "01/04/2026",
    "description": "SYNTH ONE",
    "reference": "SYN000001",
    "debit": "100.00",
    "balance": "900.00",
}
PAGE_ROW_TWO = {
    "date": "02/04/2026",
    "description": "SYNTH BACK",
    "reference": "SYN000002",
    "credit": "100.00",
    "balance": "1,000.00",
}


def test_clean_statement_has_no_findings() -> None:
    result = _clean()
    verified = verify_parse_result(result)
    assert verified.ok
    assert verified.findings == ()


def test_clean_multi_page_statement_has_no_findings() -> None:
    verified = verify_parse_result(_clean_multi())
    assert verified.ok
    assert verified.findings == ()


def test_clean_reversal_is_not_a_duplicate() -> None:
    verified = verify_parse_result(_clean_reversal())
    assert verified.ok
    assert verified.findings == ()


def test_altered_digit_is_detected() -> None:
    row_one = dataclasses.replace(_clean_rows()[0], debit=Decimal("110.00"))
    result = _with_rows(_clean(), (row_one, _clean_rows()[1]))
    findings = verify_parse_result(result).findings
    assert findings
    assert any(
        finding.rule_id in {_RULE_STATEMENT_IDENTITY, _RULE_RUNNING_BALANCE}
        and finding.severity == "BLOCKER"
        and finding.row_n == 1
        for finding in findings
    )


def test_removed_row_is_detected() -> None:
    result = _with_rows(_clean(), (_clean_rows()[0],))
    findings = verify_parse_result(result).findings
    assert findings
    assert any(
        finding.rule_id == _RULE_STATEMENT_IDENTITY and finding.severity == "BLOCKER"
        for finding in findings
    )


def test_duplicated_row_is_detected() -> None:
    clean_rows = _clean_rows()
    result = _with_rows(_clean(), clean_rows + (clean_rows[0],))
    findings = verify_parse_result(result).findings
    assert findings
    assert any(
        finding.rule_id == _RULE_DUPLICATE_ROWS
        and finding.severity == "BLOCKER"
        and finding.row_n == 1
        for finding in findings
    )


def test_duplicate_identity_with_different_amounts_is_detected() -> None:
    duplicate_one = _row(1, date(2026, 4, 1), "DUP", "R1", debit=ONE_HUNDRED, balance=NINETY_NINE)
    duplicate_two = _row(
        2, date(2026, 4, 1), "DUP", "R1", debit=Decimal("120.00"), balance=Decimal("880.00")
    )
    result = _result(
        (duplicate_one, duplicate_two),
        closing=Decimal("880.00"),
    )
    findings = verify_parse_result(result).findings
    assert any(
        finding.rule_id == _RULE_DUPLICATE_ROWS and "different amounts" in finding.message
        for finding in findings
    )


def test_swapped_debit_credit_is_detected() -> None:
    row_one = dataclasses.replace(_clean_rows()[0], debit=None, credit=ONE_HUNDRED)
    result = _with_rows(_clean(), (row_one, _clean_rows()[1]))
    findings = verify_parse_result(result).findings
    assert findings
    assert any(
        finding.rule_id in {_RULE_STATEMENT_IDENTITY, _RULE_RUNNING_BALANCE}
        and finding.severity == "BLOCKER"
        for finding in findings
    )


def test_altered_balance_is_detected() -> None:
    row_one = dataclasses.replace(_clean_rows()[0], balance=Decimal("899.00"))
    result = _with_rows(_clean(), (row_one, _clean_rows()[1]))
    findings = verify_parse_result(result).findings
    assert findings
    assert any(
        finding.rule_id == _RULE_RUNNING_BALANCE
        and finding.severity == "BLOCKER"
        and finding.row_n == 1
        for finding in findings
    )


def test_malformed_date_is_rejected_by_parser() -> None:
    page = _page_a(
        [{**PAGE_ROW_ONE, "date": "x"}, PAGE_ROW_TWO],
        "1,000.00",
        "1,000.00",
    )
    with pytest.raises(BankParseError, match="readable date"):
        parse_pages([page], input_sha256=SHA, page_count=1)


def test_date_outside_period_is_detected() -> None:
    row_two = dataclasses.replace(_clean_rows()[1], date=date(2026, 4, 3))
    result = _with_rows(_clean(), (_clean_rows()[0], row_two))
    findings = verify_parse_result(
        result,
        period_start=date(2026, 4, 1),
        period_end=date(2026, 4, 2),
    ).findings
    assert any(
        finding.rule_id == _RULE_DATE_RANGE and finding.severity == "BLOCKER" and finding.row_n == 2
        for finding in findings
    )


def test_date_order_is_detected() -> None:
    row_one = dataclasses.replace(_clean_rows()[0], date=date(2026, 4, 2))
    row_two = dataclasses.replace(_clean_rows()[1], date=date(2026, 4, 1))
    result = _with_rows(_clean(), (row_one, row_two))
    findings = verify_parse_result(result).findings
    assert any(
        finding.rule_id == _RULE_DATE_ORDER and finding.severity == "BLOCKER" and finding.row_n == 2
        for finding in findings
    )


def test_debit_and_credit_both_is_detected() -> None:
    row_one = _clean_rows()[0]
    object.__setattr__(row_one, "credit", ONE_HUNDRED)
    result = _with_rows(_clean(), (row_one, _clean_rows()[1]))
    findings = verify_parse_result(result).findings
    assert any(
        finding.rule_id == _RULE_DEBIT_CREDIT_BOTH
        and finding.severity == "BLOCKER"
        and finding.overridable is False
        for finding in findings
    )


def test_missing_page_is_detected() -> None:
    clean_multi = _clean_multi()
    result = _with_rows(clean_multi, (clean_multi.rows[0],))
    findings = verify_parse_result(result).findings
    assert any(
        finding.rule_id == _RULE_MISSING_PAGES
        and finding.severity == "BLOCKER"
        and finding.overridable
        and finding.page == 2
        for finding in findings
    )


def test_ocr_broken_chain_is_non_overridable() -> None:
    rows = (
        _row(
            1,
            date(2026, 4, 1),
            "SYNTH ONE",
            "SYN000001",
            debit=ONE_HUNDRED,
            balance=Decimal("899.00"),
            origin="OCR",
        ),
        _row(
            2,
            date(2026, 4, 2),
            "SYNTH BACK",
            "SYN000002",
            credit=ONE_HUNDRED,
            balance=ONE,
            origin="OCR",
        ),
    )
    findings = verify_parse_result(_result(rows)).findings
    assert any(
        finding.rule_id == _RULE_RUNNING_BALANCE
        and finding.severity == "BLOCKER"
        and finding.overridable is False
        for finding in findings
    )


def test_native_broken_chain_is_overridable() -> None:
    row_one = dataclasses.replace(_clean_rows()[0], balance=Decimal("899.00"))
    findings = verify_parse_result(_with_rows(_clean(), (row_one, _clean_rows()[1]))).findings
    assert any(
        finding.rule_id == _RULE_RUNNING_BALANCE
        and finding.severity == "BLOCKER"
        and finding.overridable is True
        for finding in findings
    )


def test_finding_carries_rule_version_and_source() -> None:
    row_one = dataclasses.replace(_clean_rows()[0], balance=Decimal("899.00"))
    findings = verify_parse_result(_with_rows(_clean(), (row_one, _clean_rows()[1]))).findings
    running = next(finding for finding in findings if finding.rule_id == _RULE_RUNNING_BALANCE)
    assert isinstance(running, Finding)
    assert running.rule_version == "1.0.0"
    assert running.source is not None
    assert running.source.origin == "NATIVE"
    assert running.source.page == 1
    assert running.row_n == 1


def test_findings_are_reproducible() -> None:
    row_one = dataclasses.replace(_clean_rows()[0], debit=Decimal("110.00"))
    result = _with_rows(_clean(), (row_one, _clean_rows()[1]))
    first = verify_parse_result(result).to_dict()
    second = verify_parse_result(result).to_dict()
    assert first == second


def test_unknown_layout_is_detected() -> None:
    result = ParseResult(status="UNKNOWN_LAYOUT", input_sha256=SHA, page_count=1)
    verified = verify_parse_result(result)
    assert verified.ok is False
    assert len(verified.blockers()) == 1
    assert verified.blockers()[0].rule_id == "bank.unknown_layout"


def test_multi_file_continuity() -> None:
    clean = _clean()
    assert verify_multi_file((clean, clean)).ok
    next_opening = dataclasses.replace(clean, opening_balance=Decimal("1200.00"))
    findings = verify_multi_file((clean, next_opening)).findings
    assert any(
        finding.rule_id == "bank.multi_file_continuity" and finding.severity == "BLOCKER"
        for finding in findings
    )


@pytest.mark.parametrize(
    ("opening", "debit", "credit"),
    [
        ("1000.00", "100.00", "100.00"),
        ("1000.00", "250.00", "100.00"),
        ("500.00", "100.00", "300.00"),
        ("0.00", "0.00", "0.00"),
    ],
)
def test_identity_property(opening: str, debit: str, credit: str) -> None:
    opening_amount = Decimal(opening)
    debit_amount = Decimal(debit)
    credit_amount = Decimal(credit)
    rows = (
        _row(
            1,
            date(2026, 4, 1),
            "SYNTH ONE",
            "SYN000001",
            debit=debit_amount,
            balance=opening_amount - debit_amount,
        ),
        _row(
            2,
            date(2026, 4, 2),
            "SYNTH BACK",
            "SYN000002",
            credit=credit_amount,
            balance=opening_amount - debit_amount + credit_amount,
        ),
    )
    result = _result(
        rows,
        opening_amount,
        opening_amount - debit_amount + credit_amount,
    )
    findings = verify_parse_result(result).findings
    assert not [
        finding
        for finding in findings
        if finding.rule_id in {_RULE_STATEMENT_IDENTITY, _RULE_RUNNING_BALANCE}
    ]


def test_repeated_charges_that_chain_do_not_block_export() -> None:
    day = date(2026, 4, 1)
    first = _row(1, day, "SYNTH CHARGE", "R1", debit=Decimal("9.00"), balance=Decimal("991.00"))
    second = _row(2, day, "SYNTH CHARGE", "R1", debit=Decimal("9.00"), balance=Decimal("982.00"))
    result = verify_parse_result(_result((first, second), closing=Decimal("982.00")))

    assert result.ok
    assert [(f.rule_id, f.severity, f.row_n) for f in result.findings] == [
        (_RULE_DUPLICATE_ROWS, "WARNING", 2)
    ]


def test_page_without_rows_needs_an_override_not_a_dead_end() -> None:
    row = _row(1, date(2026, 4, 1), "SYNTH", "R1", debit=ONE_HUNDRED, balance=NINETY_NINE)
    result = verify_parse_result(_result((row,), closing=NINETY_NINE, page_count=2))

    (finding,) = result.findings
    assert (finding.severity, finding.overridable, finding.page) == ("BLOCKER", True, 2)


def test_parsed_repeated_charge_reaches_verification_as_a_warning() -> None:
    row = {
        "date": "01/01/2026",
        "description": "SYNTH CHARGE",
        "reference": "SYN000001",
        "debit": "9.00",
    }
    page = _page_a(
        [{**row, "balance": "991.00"}, {**row, "balance": "982.00"}], "1,000.00", "982.00"
    )

    result = verify_parse_result(parse_pages([page], input_sha256=SHA, page_count=1))

    assert result.ok
    assert [(f.severity, f.message, f.row_n) for f in result.findings] == [
        ("WARNING", "same charge posted again under the same details", 2)
    ]
