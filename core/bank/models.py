"""Deterministic bank-statement parsing models.

The parser is a pure function over extracted pages. Every value carries a
``SourceRef`` so the UI/verification layer can show the page and engine evidence
without storing document text in these models. Amounts are ``Decimal``; serialisation
uses strings.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Literal

from core import money
from core.pdf.models import SourceRef

ParseStatus = Literal["PARSED", "UNKNOWN_LAYOUT"]


@dataclass(frozen=True, slots=True)
class BankRowSources:
    """Provenance for the six values that make up one transaction row."""

    date: SourceRef
    description: SourceRef
    reference: SourceRef
    debit: SourceRef | None
    credit: SourceRef | None
    balance: SourceRef


@dataclass(frozen=True, slots=True)
class BankRow:
    """One extracted bank transaction.

    Exactly one of ``debit`` and ``credit`` is set. ``n`` is the row number within
    the statement (1-based), not a document identifier.
    """

    n: int
    date: date
    description: str
    reference: str
    debit: Decimal | None
    credit: Decimal | None
    balance: Decimal
    page: int
    sources: BankRowSources

    def __post_init__(self) -> None:
        if self.n < 1:
            raise ValueError("BankRow.n must be >= 1")
        if (self.debit is None) == (self.credit is None):
            raise ValueError("BankRow requires exactly one of debit and credit")
        if not self.description.strip():
            raise ValueError("BankRow.description must not be blank")
        if not self.reference.strip():
            raise ValueError("BankRow.reference must not be blank")

    def to_dict(self) -> dict[str, Any]:
        return {
            "n": self.n,
            "date": self.date.isoformat(),
            "description": self.description,
            "reference": self.reference,
            "debit": None if self.debit is None else money.to_json_str(self.debit),
            "credit": None if self.credit is None else money.to_json_str(self.credit),
            "balance": money.to_json_str(self.balance),
            "page": self.page,
            "sources": {
                "date": self.sources.date.to_dict(),
                "description": self.sources.description.to_dict(),
                "reference": self.sources.reference.to_dict(),
                "debit": None if self.sources.debit is None else self.sources.debit.to_dict(),
                "credit": None if self.sources.credit is None else self.sources.credit.to_dict(),
                "balance": self.sources.balance.to_dict(),
            },
        }


@dataclass(frozen=True, slots=True)
class ParseResult:
    """Outcome of a parse. Unknown layouts are explicit and contain no rows."""

    status: ParseStatus
    input_sha256: str
    page_count: int
    layout_id: str | None = None
    bank_name: str | None = None
    opening_balance: Decimal | None = None
    closing_balance: Decimal | None = None
    opening_source: SourceRef | None = None
    closing_source: SourceRef | None = None
    rows: tuple[BankRow, ...] = ()
    total_debits: Decimal | None = None
    total_credits: Decimal | None = None

    def __post_init__(self) -> None:
        if self.status not in ("PARSED", "UNKNOWN_LAYOUT"):
            raise ValueError("ParseResult.status is invalid")
        if self.status == "PARSED" and not self.rows:
            raise ValueError("PARSED result requires at least one row")
        if self.status == "UNKNOWN_LAYOUT" and self.rows:
            raise ValueError("UNKNOWN_LAYOUT result must not contain rows")
        if self.status == "PARSED":
            if self.layout_id is None or self.bank_name is None:
                raise ValueError("PARSED result requires layout and bank")
            if self.opening_balance is None or self.closing_balance is None:
                raise ValueError("PARSED result requires opening and closing balances")
            if self.opening_source is None or self.closing_source is None:
                raise ValueError("PARSED result requires opening and closing sources")
        if self.total_debits is None:
            object.__setattr__(
                self,
                "total_debits",
                money.total(row.debit for row in self.rows if row.debit is not None),
            )
        if self.total_credits is None:
            object.__setattr__(
                self,
                "total_credits",
                money.total(row.credit for row in self.rows if row.credit is not None),
            )

    @property
    def is_parsed(self) -> bool:
        return self.status == "PARSED"

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "layout": self.layout_id,
            "bank_name": self.bank_name,
            "input_sha256": self.input_sha256,
            "page_count": self.page_count,
            "opening_balance": (
                None if self.opening_balance is None else money.to_json_str(self.opening_balance)
            ),
            "closing_balance": (
                None if self.closing_balance is None else money.to_json_str(self.closing_balance)
            ),
            "opening_source": (
                None if self.opening_source is None else self.opening_source.to_dict()
            ),
            "closing_source": (
                None if self.closing_source is None else self.closing_source.to_dict()
            ),
            "total_debits": (
                None if self.total_debits is None else money.to_json_str(self.total_debits)
            ),
            "total_credits": (
                None if self.total_credits is None else money.to_json_str(self.total_credits)
            ),
            "transactions": [row.to_dict() for row in self.rows],
        }


__all__ = [
    "BankRow",
    "BankRowSources",
    "ParseResult",
    "ParseStatus",
]
