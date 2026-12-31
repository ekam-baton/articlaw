"""Deterministic verification of parsed bank-statement rows (T-013).

The verifier is a pure function over a ``ParseResult``. It never executes
narration, never uses a model, and never returns partial rows: a ``ParseResult``
is either all-or-nothing or an explicit unknown layout. Findings are ordered
deterministically and carry rule IDs and versions so repeated runs are
reproducible.

All arithmetic is ``Decimal``. Non-overridable blockers (D-016) are those that
can only be fixed; overridable blockers still require a typed reason and audit
in the review/export layer, which T-013 does not implement.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from itertools import pairwise
from typing import Literal

from core.bank.models import BankRow, ParseResult
from core.pdf.models import SourceRef

Severity = Literal["BLOCKER", "WARNING", "INFO"]

_RULE_STATEMENT_IDENTITY = "bank.statement_identity"
_RULE_RUNNING_BALANCE = "bank.running_balance"
_RULE_DUPLICATE_ROWS = "bank.duplicate_rows"
_RULE_DEBIT_CREDIT_BOTH = "bank.debit_credit_both"
_RULE_DATE_ORDER = "bank.date_order"
_RULE_DATE_RANGE = "bank.date_range"
_RULE_MISSING_PAGES = "bank.missing_pages"
_RULE_MULTI_FILE_CONTINUITY = "bank.multi_file_continuity"
_RULE_UNKNOWN_LAYOUT = "bank.unknown_layout"

_RULE_VERSION = "1.0.0"


@dataclass(frozen=True, slots=True)
class Finding:
    """One deterministic verification finding."""

    rule_id: str
    rule_version: str
    severity: Severity
    overridable: bool
    message: str
    row_n: int | None = None
    page: int | None = None
    source: SourceRef | None = None
    details: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "rule_id": self.rule_id,
            "rule_version": self.rule_version,
            "severity": self.severity,
            "overridable": self.overridable,
            "message": self.message,
            "row_n": self.row_n,
            "page": self.page,
            "source": None if self.source is None else self.source.to_dict(),
            "details": list(self.details),
        }


@dataclass(frozen=True, slots=True)
class VerificationResult:
    """The outcome of verification: findings plus a convenience blocker filter."""

    findings: tuple[Finding, ...] = ()

    def blockers(self) -> tuple[Finding, ...]:
        return tuple(finding for finding in self.findings if finding.severity == "BLOCKER")

    def warnings(self) -> tuple[Finding, ...]:
        return tuple(finding for finding in self.findings if finding.severity == "WARNING")

    @property
    def ok(self) -> bool:
        return not self.blockers()

    def to_dict(self) -> dict[str, object]:
        return {
            "ok": self.ok,
            "findings": [finding.to_dict() for finding in self.findings],
        }


def _normalise_identity_text(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text).casefold()
    for dash in ("\u2010", "\u2011", "\u2012", "\u2013", "\u2014", "\u2212"):
        normalized = normalized.replace(dash, "-")
    return " ".join(normalized.split())


def _row_identity(row: BankRow) -> tuple[object, ...]:
    return (
        row.date,
        _normalise_identity_text(row.description),
        _normalise_identity_text(row.reference),
    )


def _row_key(row: BankRow) -> tuple[object, ...]:
    return (
        row.date,
        row.description,
        row.reference,
        row.debit,
        row.credit,
        row.balance,
    )


def _is_ocr_row(row: BankRow) -> bool:
    return any(
        source is not None and source.origin == "OCR"
        for source in (
            row.sources.date,
            row.sources.description,
            row.sources.reference,
            row.sources.debit,
            row.sources.credit,
            row.sources.balance,
        )
    )


def _duplicate_findings(rows: Sequence[BankRow]) -> tuple[Finding, ...]:
    seen: dict[tuple[object, ...], BankRow] = {}
    findings: list[Finding] = []
    for row in rows:
        identity = _row_identity(row)
        previous = seen.get(identity)
        if previous is None:
            seen[identity] = row
            continue
        if _row_key(previous) == _row_key(row):
            findings.append(
                Finding(
                    rule_id=_RULE_DUPLICATE_ROWS,
                    rule_version=_RULE_VERSION,
                    severity="BLOCKER",
                    overridable=True,
                    message="duplicate transaction row",
                    row_n=row.n,
                    page=row.page,
                    source=row.sources.balance,
                    details=(
                        f"row {previous.n} and row {row.n} share the same identity and values",
                    ),
                )
            )
            continue
        is_reversal = (
            previous.debit is not None and row.credit is not None and previous.debit == row.credit
        ) or (
            previous.credit is not None and row.debit is not None and previous.credit == row.debit
        )
        if is_reversal:
            # A same-amount debit/credit reversal is a legitimate correction.
            seen[identity] = row
            continue
        findings.append(
            Finding(
                rule_id=_RULE_DUPLICATE_ROWS,
                rule_version=_RULE_VERSION,
                severity="WARNING",
                overridable=True,
                message=(
                    "same charge posted again under the same details"
                    if (previous.debit, previous.credit) == (row.debit, row.credit)
                    else "duplicate transaction identity with different amounts"
                ),
                row_n=row.n,
                page=row.page,
                source=row.sources.balance,
                details=(f"row {previous.n} and row {row.n} share date/description/reference",),
            )
        )
    return tuple(findings)


def _statement_identity(result: ParseResult, opening: Decimal, closing: Decimal) -> Finding | None:
    credits = sum((row.credit for row in result.rows if row.credit is not None), Decimal("0.00"))
    debits = sum((row.debit for row in result.rows if row.debit is not None), Decimal("0.00"))
    expected = opening + credits - debits
    if expected == closing:
        return None
    return Finding(
        rule_id=_RULE_STATEMENT_IDENTITY,
        rule_version=_RULE_VERSION,
        severity="BLOCKER",
        overridable=not any(_is_ocr_row(row) for row in result.rows),
        message=(
            "statement identity does not hold: opening + credits - debits "
            f"= {expected}, closing = {closing}"
        ),
        details=(
            f"opening={opening}",
            f"credits={credits}",
            f"debits={debits}",
            f"computed={expected}",
            f"closing={closing}",
        ),
    )


def _running_balance_findings(result: ParseResult, opening: Decimal) -> tuple[Finding, ...]:
    findings: list[Finding] = []
    previous_balance = opening
    previous_row: BankRow | None = None
    for row in result.rows:
        expected = (
            previous_balance + (row.credit or Decimal("0.00")) - (row.debit or Decimal("0.00"))
        )
        if row.balance != expected:
            overridable = not (
                _is_ocr_row(row) or (previous_row is not None and _is_ocr_row(previous_row))
            )
            findings.append(
                Finding(
                    rule_id=_RULE_RUNNING_BALANCE,
                    rule_version=_RULE_VERSION,
                    severity="BLOCKER",
                    overridable=overridable,
                    message=(
                        f"row {row.n} running balance is {row.balance}, "
                        f"expected {expected} from opening {previous_balance}"
                    ),
                    row_n=row.n,
                    page=row.page,
                    source=row.sources.balance,
                    details=(f"previous_balance={previous_balance}", f"expected={expected}"),
                )
            )
        previous_balance = row.balance
        previous_row = row
    return tuple(findings)


def _debit_credit_both_findings(rows: Sequence[BankRow]) -> tuple[Finding, ...]:
    findings: list[Finding] = []
    for row in rows:
        if (row.debit is None) == (row.credit is None):
            findings.append(
                Finding(
                    rule_id=_RULE_DEBIT_CREDIT_BOTH,
                    rule_version=_RULE_VERSION,
                    severity="BLOCKER",
                    overridable=False,
                    message="row has both debit and credit, or neither",
                    row_n=row.n,
                    page=row.page,
                    source=row.sources.balance,
                    details=(
                        f"debit={row.debit}",
                        f"credit={row.credit}",
                    ),
                )
            )
    return tuple(findings)


def _date_order_findings(rows: Sequence[BankRow]) -> tuple[Finding, ...]:
    findings: list[Finding] = []
    for previous, row in pairwise(rows):
        if row.date < previous.date:
            findings.append(
                Finding(
                    rule_id=_RULE_DATE_ORDER,
                    rule_version=_RULE_VERSION,
                    severity="BLOCKER",
                    overridable=True,
                    message=(
                        f"row {row.n} date {row.date.isoformat()} precedes row "
                        f"{previous.n} date {previous.date.isoformat()}"
                    ),
                    row_n=row.n,
                    page=row.page,
                    source=row.sources.date,
                    details=(
                        f"previous_row={previous.n}",
                        f"previous_date={previous.date.isoformat()}",
                        f"current_date={row.date.isoformat()}",
                    ),
                )
            )
    return tuple(findings)


def _date_range_findings(
    rows: Sequence[BankRow],
    period_start: date | None,
    period_end: date | None,
) -> tuple[Finding, ...]:
    if period_start is None and period_end is None:
        return ()
    findings: list[Finding] = []
    for row in rows:
        if period_start is not None and row.date < period_start:
            message = (
                f"row {row.n} date {row.date.isoformat()} precedes period start "
                f"{period_start.isoformat()}"
            )
            findings.append(
                Finding(
                    rule_id=_RULE_DATE_RANGE,
                    rule_version=_RULE_VERSION,
                    severity="BLOCKER",
                    overridable=True,
                    message=message,
                    row_n=row.n,
                    page=row.page,
                    source=row.sources.date,
                    details=(f"period_start={period_start.isoformat()}",),
                )
            )
        if period_end is not None and row.date > period_end:
            message = (
                f"row {row.n} date {row.date.isoformat()} follows period end "
                f"{period_end.isoformat()}"
            )
            findings.append(
                Finding(
                    rule_id=_RULE_DATE_RANGE,
                    rule_version=_RULE_VERSION,
                    severity="BLOCKER",
                    overridable=True,
                    message=message,
                    row_n=row.n,
                    page=row.page,
                    source=row.sources.date,
                    details=(f"period_end={period_end.isoformat()}",),
                )
            )
    return tuple(findings)


def _missing_pages_findings(result: ParseResult) -> tuple[Finding, ...]:
    present = {row.page for row in result.rows}
    missing = [page for page in range(1, result.page_count + 1) if page not in present]
    invalid = sorted(page for page in present if page < 1 or page > result.page_count)
    findings: list[Finding] = []
    for page in missing:
        findings.append(
            Finding(
                rule_id=_RULE_MISSING_PAGES,
                rule_version=_RULE_VERSION,
                # A cover or summary page is normal, but nothing here proves this is one:
                # the reviewer must check the page and type a reason.
                severity="BLOCKER",
                overridable=True,
                message=f"statement declares page {page} but no row carries it",
                page=page,
                details=(f"page_count={result.page_count}",),
            )
        )
    for page in invalid:
        findings.append(
            Finding(
                rule_id=_RULE_MISSING_PAGES,
                rule_version=_RULE_VERSION,
                severity="BLOCKER",
                overridable=False,
                message=f"row page {page} is outside the declared page count {result.page_count}",
                page=page,
            )
        )
    return tuple(findings)


def _unknown_layout_finding(result: ParseResult) -> Finding | None:
    if result.status == "PARSED":
        return None
    return Finding(
        rule_id=_RULE_UNKNOWN_LAYOUT,
        rule_version=_RULE_VERSION,
        severity="BLOCKER",
        overridable=False,
        message="statement status is UNKNOWN_LAYOUT; no rows or balances were extracted",
    )


def verify_parse_result(
    result: ParseResult,
    *,
    period_start: date | None = None,
    period_end: date | None = None,
) -> VerificationResult:
    """Verify one parsed statement.

    The input is never mutated. Findings are ordered by rule and row so repeated
    runs produce identical output. No override API is provided: non-overridable
    findings can only be fixed, and overridable findings need a typed reason in
    the later review/export layer.
    """

    unknown = _unknown_layout_finding(result)
    if unknown is not None:
        return VerificationResult(findings=(unknown,))
    opening = result.opening_balance
    closing = result.closing_balance
    if opening is None or closing is None:
        raise ValueError("PARSED result requires opening and closing balances")
    findings: list[Finding] = []
    statement = _statement_identity(result, opening, closing)
    if statement is not None:
        findings.append(statement)
    findings.extend(_running_balance_findings(result, opening))
    findings.extend(_duplicate_findings(result.rows))
    findings.extend(_debit_credit_both_findings(result.rows))
    findings.extend(_date_order_findings(result.rows))
    findings.extend(_date_range_findings(result.rows, period_start, period_end))
    findings.extend(_missing_pages_findings(result))
    return VerificationResult(tuple(findings))


def verify_multi_file(
    results: Sequence[ParseResult],
) -> VerificationResult:
    """Verify continuity between sequentially supplied statement files.

    The next file's opening must equal the previous file's closing. Files are
    checked in the order supplied; no hidden ordering is assumed.
    """

    findings: list[Finding] = []
    for previous, current in pairwise(results):
        if previous.closing_balance == current.opening_balance:
            continue
        findings.append(
            Finding(
                rule_id=_RULE_MULTI_FILE_CONTINUITY,
                rule_version=_RULE_VERSION,
                severity="BLOCKER",
                overridable=False,
                message=(
                    f"multi-file continuity broken: previous closing "
                    f"{previous.closing_balance} != next opening {current.opening_balance}"
                ),
                page=current.page_count,
                source=current.opening_source,
                details=(
                    f"previous_closing={previous.closing_balance}",
                    f"next_opening={current.opening_balance}",
                ),
            )
        )
    return VerificationResult(tuple(findings))
