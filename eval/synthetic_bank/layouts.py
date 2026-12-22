"""Two distinctly structured fictional statement layouts, as renderer-independent drawing lists.

Both the digital PDF (selectable text) and the scanned PDF (raster image only) are drawn from the
SAME primitives, so the two variants of a statement look identical and need no PDF rasteriser.
Coordinates are PDF points on A4 (595 x 842) with the origin at the top-left, y growing downwards.
"""

from __future__ import annotations

import textwrap
from dataclasses import dataclass
from decimal import Decimal
from typing import Final, Literal

from core import money

from .model import MARKER, Statement, Transaction

__all__ = ["PAGE_HEIGHT", "PAGE_WIDTH", "Line", "Page", "Primitive", "Rect", "Text", "paginate"]

PAGE_WIDTH: Final = 595
PAGE_HEIGHT: Final = 842
Align = Literal["l", "r", "c"]


@dataclass(frozen=True)
class Text:
    x: float
    y: float  # baseline
    text: str
    size: float = 8.0
    bold: bool = False
    align: Align = "l"


@dataclass(frozen=True)
class Line:
    x1: float
    y1: float
    x2: float
    y2: float
    width: float = 0.5


@dataclass(frozen=True)
class Rect:
    x: float
    y: float
    w: float
    h: float
    width: float = 0.8


Primitive = Text | Line | Rect
Page = tuple[Primitive, ...]

_FOOTER: Final = "Fictional document generated for software testing only."


def _indian(amount: Decimal | None) -> str:
    return "" if amount is None else money.format_indian(amount)


def _western(amount: Decimal | None) -> str:
    return "" if amount is None else format(amount, ",f")


def _chunks(rows: tuple[Transaction, ...], per_page: int) -> list[tuple[Transaction, ...]]:
    return [rows[i : i + per_page] for i in range(0, len(rows), per_page)] or [()]


# ---------------------------------------------------------------- layout A: classic grid table

_A_COLS: Final = (  # (header, left edge, right edge, align)
    ("Date", 40, 100, "l"),
    ("Narration", 100, 255, "l"),
    ("Chq/Ref No.", 255, 325, "l"),
    ("Withdrawal", 325, 395, "r"),
    ("Deposit", 395, 465, "r"),
    ("Balance", 465, 555, "r"),
)


def _paginate_a(statement: Statement) -> list[Page]:
    chunks = _chunks(statement.transactions, 26)
    pages: list[Page] = []
    for index, chunk in enumerate(chunks):
        items: list[Primitive] = [
            Rect(36, 28, 523, 26, 1.2),
            Text(297, 45, MARKER, 12, True, "c"),
            Text(40, 80, statement.bank_name, 15, True),
            Text(40, 96, "ACCOUNT STATEMENT", 10, True),
            Text(40, 112, f"Account Holder: {statement.holder_name}", 9),
            Text(40, 124, f"Account No: {statement.account_number}", 9),
            Text(40, 136, "IFSC: NOT-APPLICABLE-SYNTHETIC", 9),
            Text(
                555,
                112,
                f"Statement Period: {statement.period_start:%d/%m/%Y} to "
                f"{statement.period_end:%d/%m/%Y}",
                9,
                False,
                "r",
            ),
            Text(555, 124, "Currency: INR", 9, False, "r"),
            Text(555, 136, f"Page {index + 1} of {len(chunks)}", 9, False, "r"),
        ]
        top = 150.0
        items.append(Rect(40, top, 515, 16 + 14 * (len(chunk) + 2)))
        for header, left, right, align in _A_COLS:
            x = left + 3 if align == "l" else right - 3
            items.append(Text(x, top + 11, header, 8, True, "l" if align == "l" else "r"))
        for _, left, _, _ in _A_COLS[1:]:
            items.append(Line(left, top, left, top + 16 + 14 * (len(chunk) + 2)))
        y = top + 16
        items.append(Line(40, y, 555, y))
        if index == 0:
            y += 14
            items.append(Text(103, y - 4, "Opening Balance", 8, True))
            items.append(Text(462, y - 4, _indian(statement.opening_balance), 8, True, "r"))
            items.append(Line(40, y, 555, y, 0.3))
        else:
            y += 14
            items.append(Text(103, y - 4, "Brought forward", 8, True))
            items.append(Text(462, y - 4, _indian(chunks[index - 1][-1].balance), 8, True, "r"))
            items.append(Line(40, y, 555, y, 0.3))
        for t in chunk:
            y += 14
            items += [
                Text(43, y - 4, f"{t.date:%d/%m/%Y}", 8),
                Text(103, y - 4, t.description, 8),
                Text(258, y - 4, t.reference, 8),
                Text(392, y - 4, _indian(t.debit), 8, False, "r"),
                Text(462, y - 4, _indian(t.credit), 8, False, "r"),
                Text(552, y - 4, _indian(t.balance), 8, False, "r"),
                Line(40, y, 555, y, 0.3),
            ]
        y += 14
        last = index == len(chunks) - 1
        label = "Closing Balance" if last else "Carried forward"
        shown = statement.closing_balance if last else chunk[-1].balance
        items.append(Text(103, y - 4, label, 8, True))
        items.append(Text(552, y - 4, _indian(shown), 8, True, "r"))
        items.append(Text(297, 815, _FOOTER, 7, False, "c"))
        pages.append(tuple(items))
    return pages


# ------------------------------------------------- layout B: summary box, wrapped particulars

_B_RIGHTS: Final = {"credit": 400.0, "debit": 470.0, "balance": 550.0}


def _paginate_b(statement: Statement) -> list[Page]:
    chunks = _chunks(statement.transactions, 18)
    debits = money.total(t.debit for t in statement.transactions if t.debit is not None)
    credits_ = money.total(t.credit for t in statement.transactions if t.credit is not None)
    pages: list[Page] = []
    for index, chunk in enumerate(chunks):
        items: list[Primitive] = [
            Rect(30, 24, 535, 70, 0.8),
            Text(42, 46, MARKER, 11, True),
            Text(42, 66, statement.bank_name, 13, True),
            Text(42, 84, f"Statement of account  |  Page {index + 1}/{len(chunks)}", 8),
            Text(553, 66, f"A/c {statement.account_number}", 9, True, "r"),
            Text(
                553,
                84,
                f"{statement.period_start:%d-%b-%Y} - {statement.period_end:%d-%b-%Y}",
                8,
                False,
                "r",
            ),
        ]
        top = 112.0
        if index == 0:
            items += [
                Text(42, top + 8, f"Customer: {statement.holder_name}", 9),
                Text(42, top + 22, "Branch: SYNTHETIC TEST BRANCH 000", 9),
                Rect(300, top - 4, 253, 62),
                Text(310, top + 10, "Opening balance", 8),
                Text(545, top + 10, _western(statement.opening_balance), 8, False, "r"),
                Text(310, top + 22, "Total debits", 8),
                Text(545, top + 22, _western(debits), 8, False, "r"),
                Text(310, top + 34, "Total credits", 8),
                Text(545, top + 34, _western(credits_), 8, False, "r"),
                Text(310, top + 48, "Closing balance", 8, True),
                Text(545, top + 48, _western(statement.closing_balance), 8, True, "r"),
            ]
            top += 78
        head = top + 12
        items += [
            Text(42, head, "Txn Date", 8, True),
            Text(112, head, "Particulars", 8, True),
            Text(_B_RIGHTS["credit"], head, "Credit", 8, True, "r"),
            Text(_B_RIGHTS["debit"], head, "Debit", 8, True, "r"),
            Text(_B_RIGHTS["balance"], head, "Running Balance", 8, True, "r"),
            Line(30, head + 5, 565, head + 5, 1.0),
        ]
        y = head + 5
        for t in chunk:
            y += 28
            first, *_ = textwrap.wrap(t.description, 34) or [t.description]
            items += [
                Text(42, y - 14, f"{t.date:%d-%b-%Y}", 8),
                Text(112, y - 14, first, 8),
                Text(112, y - 4, f"Ref {t.reference}", 7),
                Text(_B_RIGHTS["credit"], y - 14, _western(t.credit), 8, False, "r"),
                Text(_B_RIGHTS["debit"], y - 14, _western(t.debit), 8, False, "r"),
                Text(_B_RIGHTS["balance"], y - 14, _western(t.balance), 8, False, "r"),
                Line(30, y, 565, y, 0.25),
            ]
        if index == len(chunks) - 1:
            items.append(Text(42, y + 20, "*** End of statement ***", 8, True))
        else:
            items.append(Text(42, y + 20, "Continued on next page", 8))
        items.append(Text(297, 815, _FOOTER, 7, False, "c"))
        pages.append(tuple(items))
    return pages


def paginate(statement: Statement) -> list[Page]:
    """The drawing lists, one per page, for the statement's layout."""
    if statement.layout == "layout_a":
        return _paginate_a(statement)
    if statement.layout == "layout_b":
        return _paginate_b(statement)
    raise ValueError(f"unknown layout {statement.layout!r}")
