"""Ground truth for a synthetic statement: JSON, XLSX and an independent consistency check."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Final

from core import money

from .model import MARKER, Statement

__all__ = [
    "SCHEMA_VERSION",
    "GroundTruthError",
    "dumps_json",
    "to_ground_truth",
    "verify_ground_truth",
    "write_xlsx",
]

SCHEMA_VERSION: Final = 1
_ZERO: Final = Decimal("0.00")
_COLUMNS: Final = ("n", "date", "description", "reference", "debit", "credit", "balance")


class GroundTruthError(ValueError):
    """The ground truth is malformed or internally inconsistent."""


def _m(amount: Decimal | None) -> str | None:
    return None if amount is None else money.to_json_str(amount)


def to_ground_truth(statement: Statement) -> dict[str, Any]:
    """Plain, JSON-ready dict. Money is a string; no timestamps, so it is fully deterministic."""
    debits = money.total(t.debit for t in statement.transactions if t.debit is not None)
    credits_ = money.total(t.credit for t in statement.transactions if t.credit is not None)
    return {
        "schema_version": SCHEMA_VERSION,
        "synthetic": True,
        "marker": MARKER,
        "seed": statement.seed,
        "layout": statement.layout,
        "bank_name": statement.bank_name,
        "holder_name": statement.holder_name,
        "account_number": statement.account_number,
        "currency": "INR",
        "period_start": statement.period_start.isoformat(),
        "period_end": statement.period_end.isoformat(),
        "opening_balance": _m(statement.opening_balance),
        "closing_balance": _m(statement.closing_balance),
        "total_debits": _m(debits),
        "total_credits": _m(credits_),
        "transactions": [
            {
                "n": t.n,
                "date": t.date.isoformat(),
                "description": t.description,
                "reference": t.reference,
                "debit": _m(t.debit),
                "credit": _m(t.credit),
                "balance": _m(t.balance),
            }
            for t in statement.transactions
        ],
    }


def dumps_json(truth: dict[str, Any]) -> str:
    return json.dumps(truth, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def _dec(value: object, what: str) -> Decimal:
    if not isinstance(value, str):
        raise GroundTruthError(f"{what}: money must be a string")
    try:
        return money.from_json_str(value)
    except money.MoneyError as exc:
        raise GroundTruthError(f"{what}: {exc}") from None


def verify_ground_truth(truth: dict[str, Any]) -> None:
    """Recompute everything with Decimal and raise ``GroundTruthError`` on any inconsistency.

    Written independently of the generator so a bug in one cannot hide a bug in the other.
    """
    if not isinstance(truth, dict) or truth.get("schema_version") != SCHEMA_VERSION:
        raise GroundTruthError("unsupported or missing schema_version")
    if truth.get("synthetic") is not True or truth.get("marker") != MARKER:
        raise GroundTruthError("missing SYNTHETIC marker")
    rows = truth.get("transactions")
    if not isinstance(rows, list) or not rows:
        raise GroundTruthError("no transactions")
    balance = _dec(truth.get("opening_balance"), "opening_balance")
    debits = credits_ = _ZERO
    previous: date | None = None
    start = date.fromisoformat(str(truth.get("period_start")))
    end = date.fromisoformat(str(truth.get("period_end")))
    for expected_n, row in enumerate(rows, start=1):
        label = f"row {expected_n}"
        if row.get("n") != expected_n:
            raise GroundTruthError(f"{label}: numbering is not continuous")
        when = date.fromisoformat(str(row.get("date")))
        if not start <= when <= end or (previous is not None and when < previous):
            raise GroundTruthError(f"{label}: date out of period or out of order")
        previous = when
        if not row.get("description") or not row.get("reference"):
            raise GroundTruthError(f"{label}: blank description or reference")
        debit, credit = row.get("debit"), row.get("credit")
        if (debit is None) == (credit is None):
            raise GroundTruthError(f"{label}: exactly one of debit and credit is required")
        if debit is not None:
            amount = _dec(debit, f"{label} debit")
            balance, debits = money.subtract(balance, amount), money.add(debits, amount)
        else:
            amount = _dec(credit, f"{label} credit")
            balance, credits_ = money.add(balance, amount), money.add(credits_, amount)
        if amount <= _ZERO:
            raise GroundTruthError(f"{label}: amount must be positive")
        if _dec(row.get("balance"), f"{label} balance") != balance:
            raise GroundTruthError(f"{label}: running balance is wrong")
    if _dec(truth.get("closing_balance"), "closing_balance") != balance:
        raise GroundTruthError("closing balance does not equal opening + credits - debits")
    if _dec(truth.get("total_debits"), "total_debits") != debits:
        raise GroundTruthError("total_debits is wrong")
    if _dec(truth.get("total_credits"), "total_credits") != credits_:
        raise GroundTruthError("total_credits is wrong")


def write_xlsx(truth: dict[str, Any], path: Path) -> None:
    """Write the ground truth as XLSX. Amounts are TEXT cells so no float can enter the file."""
    from openpyxl import Workbook

    wb = Workbook()
    fixed = datetime(2026, 1, 1, tzinfo=UTC).replace(tzinfo=None)
    wb.properties.created = wb.properties.modified = fixed
    wb.properties.creator = "synthetic-fixture-generator"
    meta = wb.active
    assert meta is not None  # noqa: S101
    meta.title = "statement"
    for key in (
        "marker",
        "seed",
        "layout",
        "bank_name",
        "holder_name",
        "account_number",
        "currency",
        "period_start",
        "period_end",
        "opening_balance",
        "closing_balance",
        "total_debits",
        "total_credits",
    ):
        meta.append([key, str(truth[key])])
    sheet = wb.create_sheet("transactions")
    sheet.append(list(_COLUMNS))
    for row in truth["transactions"]:
        sheet.append([str(row[c]) if row[c] is not None else None for c in _COLUMNS])
    wb.save(path)
