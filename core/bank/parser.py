"""Deterministic parser for the synthetic bank-statement layouts.

The parser consumes extracted pages (native words or OCR lines), detects an exact
template, and produces rows with a ``SourceRef`` per value. It never executes or
interprets narration text; it only reads text and boxes. Dates are parsed with the
template's explicit format and never guessed.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Literal

import pypdf

from core import money
from core.ocr.models import (
    OcrEngine,
    OcrFailure,
    OcrOptions,
    OcrPageRef,
    ocr_page_as_extraction,
)
from core.pdf.models import BBox, PageExtraction, SourceRef, Word
from core.pdf.pipeline import extract_pages

from .models import BankRow, BankRowSources, ParseResult
from .templates import DEFAULT_TEMPLATES, LayoutTemplate, TemplateRegistry

# Largest gap between a row's lines, and the closest two cells may sit, in points.
_CONTINUATION_GAP = 16.0
_CELL_GAP = 4.0
_FOOTER_BAND = 0.08
_MONEY_TOKEN = re.compile(r"[+-]?₹?[\d,]+\.\d{2}")
_FOOTER_LINE = re.compile(
    r"continued on next page\.?|\*{3} ?end of statement ?\*{3}|page \d+ of \d+"
    r"|this is a (?:computer|system)[- ]generated statement.*"
)

__all__ = [
    "BankParseError",
    "UnknownLayoutError",
    "parse_pages",
    "parse_pdf",
    "DEFAULT_TEMPLATES",
]


class BankParseError(ValueError):
    """A statement was found but could not be parsed deterministically."""


class UnknownLayoutError(BankParseError):
    """No exact template matched; the caller must not treat this as empty rows."""


@dataclass(frozen=True, slots=True)
class _Line:
    text: str
    bbox: BBox
    source: SourceRef
    y0: float
    y1: float
    words: tuple[Word, ...]

    @property
    def page(self) -> int:
        return self.source.page


@dataclass
class _RowAccumulator:
    date: date
    page: int
    date_source: SourceRef
    description: str = ""
    description_source: SourceRef | None = None
    reference: str = ""
    reference_source: SourceRef | None = None
    debit: Decimal | None = None
    debit_source: SourceRef | None = None
    credit: Decimal | None = None
    credit_source: SourceRef | None = None
    balance: Decimal | None = None
    balance_source: SourceRef | None = None
    last_y: float = 0.0

    def set_description(self, text: str, source: SourceRef) -> None:
        if not text.strip():
            return
        if self.description:
            self.description = f"{self.description} {text}".strip()
        else:
            self.description = text.strip()
            self.description_source = source

    def set_reference(self, text: str, source: SourceRef) -> None:
        value = text.strip()
        if not value:
            return
        if self.reference:
            raise BankParseError("more than one reference for a transaction row")
        self.reference = value
        self.reference_source = source

    def set_amount(
        self, role: Literal["debit", "credit", "balance"], text: str, source: SourceRef
    ) -> None:
        value = _parse_amount(text, role)
        if role in ("debit", "credit") and value < 0:
            raise BankParseError(f"{role} amount must not be negative")
        # A second amount for the same column means another row ran into this one.
        if getattr(self, role) is not None:
            raise BankParseError(f"more than one {role} amount for a transaction row")
        if role == "debit":
            self.debit = value
            self.debit_source = source
        elif role == "credit":
            self.credit = value
            self.credit_source = source
        else:
            self.balance = value
            self.balance_source = source


def _parse_amount(text: str, role: str) -> Decimal:
    try:
        return money.parse_amount(text)
    except money.MoneyError as exc:
        raise BankParseError(f"invalid {role} amount in source text") from exc


def _build_lines(page: PageExtraction) -> tuple[_Line, ...]:
    """Group words into visual lines by baseline, then concatenate in x order."""

    if not page.words:
        return ()
    ordered = sorted(
        page.words, key=lambda word: (word.bbox.to_float()[1], word.bbox.to_float()[0])
    )
    groups: list[list[Word]] = []
    for word in ordered:
        y = word.bbox.to_float()[1]
        if groups and abs(y - groups[-1][0].bbox.to_float()[1]) <= 2.0:
            groups[-1].append(word)
        else:
            groups.append([word])
    lines: list[_Line] = []
    for group in groups:
        ordered_words = tuple(sorted(group, key=lambda word: word.bbox.to_float()[0]))
        text = " ".join(word.text for word in ordered_words)
        first = ordered_words[0]
        lines.append(
            _Line(
                text=text,
                bbox=first.bbox,
                source=first.source,
                y0=first.bbox.to_float()[1],
                y1=max(word.bbox.to_float()[3] for word in ordered_words),
                words=ordered_words,
            )
        )
    # PDF points have their origin at the bottom-left (y grows upward); image pixels
    # normally have their origin at the top-left (y grows downward). Sort lines
    # top-to-bottom for whichever convention the page uses.
    pdf_points = (
        page.page_units == "points" and bool(page.words) and page.words[0].bbox.origin == "pdf"
    )
    lines.sort(key=lambda line: line.y0, reverse=pdf_points)
    return tuple(lines)


def _line_value(line: _Line, template: LayoutTemplate, role: str) -> tuple[str, SourceRef | None]:
    words = template.words_in(line.words, role)
    if not words:
        return "", None
    text = " ".join(word.text for word in words)
    return text, words[0].source


def _date(text: str, template: LayoutTemplate) -> date:
    try:
        return datetime.strptime(text, template.date_format).date()
    except ValueError as exc:
        raise BankParseError(
            f"date {text!r} does not match template {template.date_format!r}"
        ) from exc


def _is_header(line: _Line, template: LayoutTemplate) -> bool:
    return line.text.strip().lower().startswith(("date", "txn date"))


def _is_amount(text: str) -> bool:
    try:
        money.parse_amount(text)
    except money.MoneyError:
        return False
    return True


def _description_prefixes(text: str, labels: Sequence[str]) -> bool:
    normalized = text.strip().lower()
    return any(normalized.startswith(label.lower()) for label in labels)


def _is_summary_line(line: _Line, template: LayoutTemplate) -> bool:
    """True for a footer/total line, not a transaction with a misleading narration.

    Layout A puts balance labels in the description column and the amount in the
    credit/balance column. Layout B puts them in the credit column and the total in
    the balance column. A debit amount always makes the line a transaction attempt.
    """

    if _has_date(line, template):
        return False
    description, _ = _line_value(line, template, "description")
    debit_text, _ = _line_value(line, template, "debit")
    credit_text, _ = _line_value(line, template, "credit")
    balance_text, _ = _line_value(line, template, "balance")
    debit_amount = bool(debit_text and _is_amount(debit_text))
    credit_amount = bool(credit_text and _is_amount(credit_text))
    balance_amount = bool(balance_text and _is_amount(balance_text))
    if debit_amount:
        return False

    labels = (
        template.opening_labels
        + template.closing_labels
        + template.carry_labels
        + template.total_debit_labels
        + template.total_credit_labels
    )
    in_description = _description_prefixes(description, labels)
    in_credit = _description_prefixes(credit_text, labels)
    if not (in_description or in_credit):
        return False
    if in_description:
        # Layout A: a balance label with a movement and a balance is a transaction.
        if credit_amount and balance_amount:
            return False
        return credit_amount or balance_amount
    # Layout B: the label sits in the credit column and the total in the balance column.
    return balance_amount and not credit_amount


def _is_whole_label(text: str, labels: Sequence[str]) -> bool:
    return text.strip().rstrip(":").strip().lower() in {label.lower() for label in labels}


def _header_index(lines: Sequence[_Line], template: LayoutTemplate) -> int:
    """Index of the column-header line, or 0 when the page has none."""

    return next((i for i, line in enumerate(lines) if _is_header(line, template)), 0)


def _runs_across_reference_column(line: _Line, template: LayoutTemplate) -> bool:
    """True when narration text touches or crosses into a separate reference column."""

    if template.reference_line_prefix is not None:
        return False
    edge = template.column("reference").x0
    boxes = [word.bbox.to_float() for word in line.words]
    return any(
        (left[0] + left[2]) / 2 < edge <= (right[0] + right[2]) / 2
        and right[0] - left[2] < _CELL_GAP
        for left, right in zip(boxes, boxes[1:], strict=False)
    )


def _is_page_footer(line: _Line, page: PageExtraction, template: LayoutTemplate) -> bool:
    """Text in the bottom band of a page with no date and no figures in amount columns."""

    pdf_origin = page.page_units == "points" and line.words[0].bbox.origin == "pdf"
    height = float(page.page_height)
    from_bottom = line.y0 if pdf_origin else height - line.y0
    if from_bottom > height * _FOOTER_BAND or _line_value(line, template, "date")[0]:
        return False
    return not any(
        re.search(r"\d", _line_value(line, template, role)[0])
        for role in ("debit", "credit", "balance")
    )


def _printed_period(
    pages: Sequence[PageExtraction], template: LayoutTemplate
) -> tuple[date, date] | None:
    lines = _build_lines(pages[0])
    for line in lines[: _header_index(lines, template)]:
        found: list[date] = []
        for token in line.text.split():
            try:
                found.append(_date(token, template))
            except BankParseError:
                continue
        if len(found) == 2:
            return found[0], found[1]
    return None


def _one_value(
    found: Sequence[tuple[Decimal, SourceRef]], name: str
) -> tuple[Decimal, SourceRef] | None:
    if len({value for value, _source in found}) > 1:
        raise BankParseError(f"statement prints conflicting {name} values")
    return found[0] if found else None


def _is_label_balance_line(line: _Line, template: LayoutTemplate, labels: Sequence[str]) -> bool:
    """True for an opening/closing/carry label line with its amount column populated."""

    if _has_date(line, template):
        return False
    description, _ = _line_value(line, template, "description")
    reference, _ = _line_value(line, template, "reference")
    if reference.strip() and description.strip() and description.strip() != reference.strip():
        # A narration that repeats a balance label and carries a different
        # reference is not the statement's opening/closing footer; it must not
        # override it. Layout B shares the description/reference columns, so an
        # identical value in both is the label itself, not a separate reference.
        return False
    debit_text, _ = _line_value(line, template, "debit")
    credit_text, _ = _line_value(line, template, "credit")
    balance_text, _ = _line_value(line, template, "balance")
    debit_amount = bool(debit_text and _is_amount(debit_text))
    credit_amount = bool(credit_text and _is_amount(credit_text))
    balance_amount = bool(balance_text and _is_amount(balance_text))
    if debit_amount:
        return False
    if _is_whole_label(description, labels):
        if credit_amount and balance_amount:
            return False
        return credit_amount or balance_amount
    return balance_amount and not credit_amount and _is_whole_label(credit_text, labels)


def _looks_like_transaction(line: _Line, template: LayoutTemplate) -> bool:
    """True for a line that carries transaction evidence, whatever its date says."""

    if _is_summary_line(line, template):
        return False
    date_text, _ = _line_value(line, template, "date")
    movement = [_line_value(line, template, role)[0] for role in ("debit", "credit")]
    balance = _line_value(line, template, "balance")[0]
    description, _ = _line_value(line, template, "description")
    reference, _ = _line_value(line, template, "reference")
    amount_texts = [*movement, balance]
    has_amount = any(_is_amount(text) for text in amount_texts)
    has_text = bool(description.strip() or reference.strip())
    # A damaged date next to any other transaction column is a transaction attempt,
    # even when the amount columns are empty: the row is incomplete, not a note.
    dated = (
        bool(date_text)
        and re.search(r"\d", date_text) is not None
        and re.search(r"[-/]", date_text) is not None
    )
    if (
        date_text
        and re.search(r"\d", date_text) is not None
        and any(text.strip() for text in amount_texts)
        and not _is_header_text(line, template)
    ):
        return True
    if dated:
        return has_amount or has_text
    # Without a date-like value, an amount is a transaction attempt. A bare
    # description/reference is treated as a note or continuation line.
    return has_amount


def _has_date(line: _Line, template: LayoutTemplate) -> bool:
    text, _ = _line_value(line, template, "date")
    if not text:
        return False
    try:
        _date(text, template)
    except BankParseError:
        return False
    return True


def _finalize(row: _RowAccumulator, number: int) -> BankRow:
    if not row.description or row.description_source is None:
        raise BankParseError("transaction row is missing a description")
    if not row.reference or row.reference_source is None:
        raise BankParseError("transaction row is missing a reference")
    if row.balance is None or row.balance_source is None:
        raise BankParseError("transaction row is missing a balance")
    if (row.debit is None) == (row.credit is None):
        raise BankParseError("transaction row must have exactly one of debit and credit")
    if (row.debit is None) != (row.debit_source is None):
        raise BankParseError("debit amount is missing its source")
    if (row.credit is None) != (row.credit_source is None):
        raise BankParseError("credit amount is missing its source")
    if (row.balance is None) != (row.balance_source is None):
        raise BankParseError("balance is missing its source")
    return BankRow(
        n=number,
        date=row.date,
        description=row.description.strip(),
        reference=row.reference.strip(),
        debit=row.debit,
        credit=row.credit,
        balance=row.balance,
        page=row.page,
        sources=BankRowSources(
            date=row.date_source,
            description=row.description_source,
            reference=row.reference_source,
            debit=row.debit_source,
            credit=row.credit_source,
            balance=row.balance_source,
        ),
    )


def _line_amount_for_label(line: _Line, template: LayoutTemplate) -> tuple[str, SourceRef | None]:
    """Return the amount on a balance-label line.

    Layout A puts the opening balance in the credit column (x 462) while the closing
    balance uses the balance column (x 552); layouts may do either. Use the balance
    column first and fall back to the credit column so the label amount is unambiguous.
    """

    balance_text, balance_source = _line_value(line, template, "balance")
    if balance_text and balance_source is not None:
        return balance_text, balance_source
    credit_text, credit_source = _line_value(line, template, "credit")
    if credit_text and credit_source is not None:
        return credit_text, credit_source
    debit_text, debit_source = _line_value(line, template, "debit")
    if debit_text and debit_source is not None:
        return debit_text, debit_source
    return "", None


def _reference_continuation_value(text: str, prefix: str) -> str:
    match = re.match(
        rf"^{re.escape(prefix)}[\s:.\-]+(.*)$",
        text.strip(),
        flags=re.IGNORECASE,
    )
    return match.group(1).strip() if match else ""


def _reference_value_has_amount(value: str) -> bool:
    return any(_MONEY_TOKEN.fullmatch(token) for token in value.split())


def _is_reference_continuation(text: str, prefix: str) -> bool:
    """True only for a delimited ``Ref`` token, not a word such as ``Refund``."""

    stripped = text.lstrip()
    if not stripped.upper().startswith(prefix.upper()):
        return False
    remainder = stripped[len(prefix) :]
    if not remainder or remainder[0] not in " \t:.-":
        return False
    return bool(_reference_continuation_value(text, prefix))


def _line_words_outside_columns(line: _Line, template: LayoutTemplate) -> bool:
    for word in line.words:
        x0, _y0, x1, _y1 = word.bbox.to_float()
        centre = (x0 + x1) / 2
        if not any(column.contains(centre) for column in template.columns):
            return True
    return False


_NOTE_PATTERN = re.compile(
    r"(?:fictional document|continued on next|end of statement|page \d|note:|\*\*\*)"
)


def _is_note_line(line: _Line, template: LayoutTemplate) -> bool:
    if _is_header(line, template) or _is_summary_line(line, template):
        return True
    return _NOTE_PATTERN.match(line.text.strip().lower()) is not None


def _line_has_transaction_evidence(line: _Line, template: LayoutTemplate) -> bool:
    date_text, _ = _line_value(line, template, "date")
    if date_text.strip():
        return True
    for role in ("debit", "credit", "balance"):
        text, _ = _line_value(line, template, role)
        if text.strip():
            return True
    reference, _ = _line_value(line, template, "reference")
    if reference.strip():
        return True
    description, _ = _line_value(line, template, "description")
    return bool(description.strip()) and not _is_note_line(line, template)


_HEADER_TEXT_MARKERS = (
    "synthetic — not a real bank statement",
    "not a real bank statement",
    "statement of account",
    "account statement",
    "statement bank",
    "account holder",
    "customer:",
    "branch:",
    "period:",
    "account no",
    "ifsc:",
    "currency:",
    "opening balance",
    "closing balance",
    "total debits",
    "total credits",
)


_PERIOD_PATTERN = re.compile(
    r"(?:(?:statement )?period\s*:\s*|from\s+)?"
    r"\d{1,2}[/-]\d{1,2}[/-]\d{2,4}\s*(?:-|–|—|to|,)\s*\d{1,2}[/-]\d{1,2}[/-]\d{2,4}"
)


def _is_period_header(line: _Line, template: LayoutTemplate) -> bool:
    return _PERIOD_PATTERN.match(line.text.strip().lower()) is not None


def _is_account_header(line: _Line, template: LayoutTemplate) -> bool:
    text = line.text.strip().lower()
    return (
        text.startswith("a/c") or text.startswith("account no") or text.startswith("account number")
    )


def _is_header_text(line: _Line, template: LayoutTemplate) -> bool:
    """True for bank/title/account lines that are not a continuation row."""

    text = line.text.lower()
    if _is_period_header(line, template) or _is_account_header(line, template):
        return True
    stripped = text.strip()
    if stripped.startswith(_HEADER_TEXT_MARKERS) or _NOTE_PATTERN.match(stripped):
        return True
    return any(stripped.startswith(bank.lower()) for bank in template.bank_names)


def _line_has_numeric_amount(line: _Line, template: LayoutTemplate) -> bool:
    for role in ("debit", "credit", "balance"):
        amount_text, _ = _line_value(line, template, role)
        try:
            _parse_amount(amount_text, role)
        except BankParseError:
            continue
        return True
    return False


def _line_has_outside_date_or_amount(line: _Line, template: LayoutTemplate) -> bool:
    for word in line.words:
        x0, _y0, x1, _y1 = word.bbox.to_float()
        centre = (x0 + x1) / 2
        if any(column.contains(centre) for column in template.columns):
            continue
        text = word.text.strip()
        if not text:
            continue
        try:
            _date(text, template)
            return True
        except BankParseError:
            pass
        try:
            _parse_amount(text, "amount")
        except BankParseError:
            continue
        if "." in text or "," in text or text.startswith(("+", "-", "₹")):
            return True
    return False


def _has_later_transaction(lines: Sequence[_Line], index: int, template: LayoutTemplate) -> bool:
    for later in lines[index + 1 :]:
        if _has_date(later, template) and _looks_like_transaction(later, template):
            return True
    return False


def _is_split_continuation(line: _Line, template: LayoutTemplate) -> bool:
    if _has_date(line, template) or _is_note_line(line, template):
        return False
    label_text = " ".join(
        _line_value(line, template, role)[0] for role in ("description", "reference")
    )
    if _contains_any_label(
        label_text,
        template.opening_labels + template.closing_labels + template.carry_labels,
    ) and not _line_has_numeric_amount(line, template):
        return False
    return _line_has_transaction_evidence(line, template)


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


def _check_duplicate_row(row: BankRow, seen_by_identity: dict[tuple[object, ...], BankRow]) -> None:
    identity = _row_identity(row)
    previous = seen_by_identity.get(identity)
    if previous is None:
        seen_by_identity[identity] = row
        return
    if _row_key(previous) == _row_key(row):
        raise BankParseError("duplicate transaction row")
    is_reversal = (
        previous.debit is not None and row.credit is not None and previous.debit == row.credit
    ) or (previous.credit is not None and row.debit is not None and previous.credit == row.debit)
    # The same charge posted again (same side and amount, a new balance) is normal; the
    # balance chain proves the arithmetic and T-013 warns the reviewer about it.
    repeated = previous.debit == row.debit and previous.credit == row.credit
    if is_reversal or repeated:
        seen_by_identity[identity] = row
        return
    raise BankParseError("duplicate transaction identity with different amounts")


def _contains_any_label(text: str, labels: Sequence[str]) -> bool:
    lowered = text.lower()
    return any(label.lower() in lowered for label in labels)


def _is_transaction_like_for_totals(line: _Line, template: LayoutTemplate) -> bool:
    # Transaction rows carry a date; footer total lines do not. This keeps the
    # actual Total debits/Total credits lines while excluding a row whose
    # narration happens to contain the words "Total debits".
    return _has_date(line, template)


def _find_printed_totals(
    pages: Sequence[PageExtraction], template: LayoutTemplate
) -> list[tuple[Decimal, Decimal]]:
    blocks: list[tuple[Decimal, Decimal]] = []
    for page in pages:
        page_debits: Decimal | None = None
        page_credits: Decimal | None = None
        for line in _build_lines(page):
            if _is_transaction_like_for_totals(line, template):
                continue
            label_text = " ".join(
                _line_value(line, template, role)[0]
                for role in ("description", "reference", "credit", "debit")
            )
            if _contains_any_label(label_text, template.total_debit_labels):
                amount_text, _ = _line_amount_for_label(line, template)
                if amount_text:
                    page_debits = _parse_amount(amount_text, "balance")
            if _contains_any_label(label_text, template.total_credit_labels):
                amount_text, _ = _line_amount_for_label(line, template)
                if amount_text:
                    page_credits = _parse_amount(amount_text, "balance")
        if page_debits is not None or page_credits is not None:
            blocks.append(
                (
                    page_debits if page_debits is not None else Decimal("0.00"),
                    page_credits if page_credits is not None else Decimal("0.00"),
                )
            )
    return blocks


def _parse_pages(
    pages: Sequence[PageExtraction], template: LayoutTemplate
) -> tuple[tuple[BankRow, ...], tuple[Decimal, SourceRef], tuple[Decimal, SourceRef]]:
    rows: list[BankRow] = []
    current: _RowAccumulator | None = None
    seen_rows = 0

    def flush() -> None:
        nonlocal current, seen_rows
        if current is not None:
            _commit(_finalize(current, len(rows) + 1))
            seen_rows += 1
            current = None

    previous_balance = None
    openings: list[tuple[Decimal, SourceRef]] = []  # balance lines above the first row
    closings: list[tuple[Decimal, SourceRef]] = []
    seen_by_identity: dict[tuple[object, ...], BankRow] = {}

    def _commit(finalized: BankRow) -> None:
        _check_duplicate_row(finalized, seen_by_identity)
        rows.append(finalized)

    for page in pages:
        # A row never spans pages; flush any open row before the next page's header.
        if current is not None:
            _commit(_finalize(current, len(rows) + 1))
            seen_rows += 1
            current = None
        if page.page_number > 1:
            page_lines = _build_lines(page)
            first_row = next(
                (
                    line
                    for line in page_lines[_header_index(page_lines, template) :]
                    if not (
                        _is_header(line, template)
                        or _is_summary_line(line, template)
                        or _is_header_text(line, template)
                    )
                ),
                None,
            )
            if first_row is not None and _is_split_continuation(first_row, template):
                raise BankParseError("page starts with a continuation; the row spans a page break")
            if previous_balance is not None:
                page_lines = _build_lines(page)
                first_data_index = next(
                    (
                        index
                        for index, line in enumerate(page_lines)
                        if not (
                            _is_header(line, template)
                            or _is_summary_line(line, template)
                            or _is_header_text(line, template)
                        )
                    ),
                    None,
                )
                if first_data_index is not None:
                    for line in page_lines[:first_data_index]:
                        if not _is_summary_line(line, template):
                            continue
                        description_text, _ = _line_value(line, template, "description")
                        if _contains_any_label(
                            description_text,
                            template.total_debit_labels + template.total_credit_labels,
                        ):
                            continue
                        balance_text, _ = _line_amount_for_label(line, template)
                        if not balance_text:
                            continue
                        carry_balance = _parse_amount(balance_text, "balance")
                        if carry_balance != previous_balance:
                            raise BankParseError(
                                f"page {page.page_number} carry-forward balance {carry_balance} "
                                f"differs from the previous closing {previous_balance}"
                            )
        lines = _build_lines(page)
        header_index = _header_index(lines, template)
        for position, line in enumerate(lines):
            date_text, date_source = _line_value(line, template, "date")
            # Fail closed: never skip or merge a line that looks like a transaction.
            if not _has_date(line, template) and _looks_like_transaction(line, template):
                raise BankParseError(
                    f"page {page.page_number} has a transaction line without a readable date"
                )
            if position < header_index:
                continue  # bank name, address and account block above the column header
            for labels, preamble in (
                (template.opening_labels, openings),
                (template.closing_labels, closings),
                (template.carry_labels, None),
            ):
                if not _is_label_balance_line(line, template, labels):
                    continue
                amount_text, amount_source = _line_amount_for_label(line, template)
                if amount_source is None:
                    continue
                amount = _parse_amount(amount_text, "balance")
                running = current.balance if current is not None else None
                if running is None and rows:
                    running = rows[-1].balance
                if running is None:
                    if preamble is not None:
                        preamble.append((amount, amount_source))
                elif amount != running:
                    raise BankParseError("printed balance line differs from the running balance")
            if (
                not _is_note_line(line, template)
                and not _is_header_text(line, template)
                and (
                    _line_has_transaction_evidence(line, template)
                    or _line_has_outside_date_or_amount(line, template)
                )
                and _line_words_outside_columns(line, template)
            ):
                raise BankParseError("text outside the template columns")
            if date_text:
                try:
                    parsed_date = _date(date_text, template)
                except BankParseError as exc:
                    # Header/footer/summary lines before the first data row (bank name,
                    # "Date", "Opening Balance", etc.) are not rows. A malformed date
                    # after a row has started is an error, never a skipped row. A
                    # note/footer without any digits in the date column (for example
                    # "Continued on next") is not a date row.
                    if current is None:
                        if (
                            not _is_header(line, template)
                            and not _is_summary_line(line, template)
                            and not _is_note_line(line, template)
                            and not _is_header_text(line, template)
                            and (
                                _line_has_numeric_amount(line, template)
                                or _line_value(line, template, "reference")[0].strip()
                                or _line_value(line, template, "description")[0].strip()
                            )
                        ):
                            raise BankParseError(
                                f"page {page.page_number} has a row with an unreadable date"
                            ) from exc
                        continue
                    if not any(character.isdigit() for character in date_text):
                        has_amount_or_reference = (
                            _line_has_numeric_amount(line, template)
                            or _line_value(line, template, "reference")[0].strip()
                        )
                        if has_amount_or_reference and not _is_note_line(line, template):
                            raise BankParseError(
                                f"page {page.page_number} has a row with an unreadable date"
                            ) from exc
                        continue
                    raise
                if current is not None:
                    _commit(_finalize(current, len(rows) + 1))
                    seen_rows += 1
                    current = None
                if date_source is None:
                    raise BankParseError("date value is missing its source")
                current = _RowAccumulator(
                    date=parsed_date, page=page.page_number, date_source=date_source
                )
                current.last_y = line.y0
                if _runs_across_reference_column(line, template):
                    raise BankParseError("narration runs into the reference column")
                # Row start: description, reference (non-reference-line layouts) and amounts.
                description_text, description_source = _line_value(line, template, "description")
                if description_text and description_source is not None:
                    current.set_description(description_text, description_source)
                if template.reference_line_prefix is None:
                    reference_text, reference_source = _line_value(line, template, "reference")
                    if reference_text and reference_source is not None:
                        current.set_reference(reference_text, reference_source)
                debit_text, debit_source = _line_value(line, template, "debit")
                credit_text, credit_source = _line_value(line, template, "credit")
                balance_text, balance_source = _line_value(line, template, "balance")
                if debit_text and debit_source is not None:
                    current.set_amount("debit", debit_text, debit_source)
                if credit_text and credit_source is not None:
                    current.set_amount("credit", credit_text, credit_source)
                if balance_text and balance_source is not None:
                    current.set_amount("balance", balance_text, balance_source)
                continue

            if current is None:
                # Header/footer/summary lines are handled below; they cannot start a row.
                continue

            # A closing/carry/total label normally ends the data block. If a later
            # transaction appears on the same page, the label is a narration (for
            # example "Carried forward" before the next entry), so append it rather
            # than truncating the row above.
            if _is_summary_line(line, template):
                page_lines = _build_lines(page)
                index = page_lines.index(line)
                if _has_later_transaction(page_lines, index, template):
                    balance_text, _ = _line_value(line, template, "balance")
                    if balance_text and current.balance is not None:
                        balance = _parse_amount(balance_text, "balance")
                        if balance != current.balance:
                            raise BankParseError(
                                "carry-forward balance differs before a later transaction"
                            )
                    description_text, _ = _line_value(line, template, "description")
                    if description_text:
                        current.set_description(description_text, line.source)
                    current.last_y = line.y0
                    continue
                flush()
                continue
            if _FOOTER_LINE.fullmatch(line.text.strip().lower()):
                continue
            if abs(line.y0 - current.last_y) > _CONTINUATION_GAP:
                # Footer/end-of-statement/notes outside the row's vertical band.
                if (
                    not _is_page_footer(line, page, template)
                    and not _is_note_line(line, template)
                    and not _is_header_text(line, template)
                    and (
                        _line_has_transaction_evidence(line, template)
                        or _line_has_outside_date_or_amount(line, template)
                    )
                ):
                    raise BankParseError("text too far below its row; refusing to skip or merge it")
                continue
            if template.reference_line_prefix is None and (
                _runs_across_reference_column(line, template)
                or _line_value(line, template, "reference")[0].strip()
                not in ("", current.reference)
            ):
                raise BankParseError("reference column text on a continuation line")

            # A delimited "Ref ..." line is a reference continuation, not a narration line.
            if template.reference_line_prefix is not None:
                ref_text, ref_source = _line_value(line, template, "description")
                prefix = template.reference_line_prefix
                if ref_source is not None and _is_reference_continuation(ref_text, prefix):
                    value = _reference_continuation_value(ref_text, prefix)
                    if _reference_value_has_amount(value):
                        raise BankParseError("reference continuation line carries an amount")
                    debit_text, _ = _line_value(line, template, "debit")
                    credit_text, _ = _line_value(line, template, "credit")
                    balance_text, _ = _line_value(line, template, "balance")
                    if debit_text or credit_text or balance_text:
                        raise BankParseError("reference continuation line carries an amount")
                    if not value:
                        raise BankParseError("reference continuation line is not a reference value")
                    current.set_reference(value, ref_source)
                    current.last_y = line.y0
                    continue

            debit_text, debit_source = _line_value(line, template, "debit")
            credit_text, credit_source = _line_value(line, template, "credit")
            balance_text, balance_source = _line_value(line, template, "balance")
            if debit_text or credit_text or balance_text:
                if debit_text and debit_source is not None:
                    current.set_amount("debit", debit_text, debit_source)
                if credit_text and credit_source is not None:
                    current.set_amount("credit", credit_text, credit_source)
                if balance_text and balance_source is not None:
                    current.set_amount("balance", balance_text, balance_source)
                current.last_y = line.y0
                continue

            description_text, description_source = _line_value(line, template, "description")
            if description_text and description_source is not None:
                current.set_description(description_text, description_source)
                current.last_y = line.y0
                continue

            # Otherwise this is a header/footer/notes line; ignore it.

        previous_balance = rows[-1].balance if rows else None

    flush()

    # Opening/closing labels are matched in the description column and require the
    # amount column; a transaction whose narration mentions a balance is not one.
    opening = _one_value(openings, "opening balance")
    closing: tuple[Decimal, SourceRef] | None = None
    for page in pages:
        for line in _build_lines(page):
            if opening is None and _is_label_balance_line(line, template, template.opening_labels):
                amount_text, amount_source = _line_amount_for_label(line, template)
                if amount_source is not None:
                    opening = (_parse_amount(amount_text, "balance"), amount_source)
            if _is_label_balance_line(line, template, template.closing_labels):
                amount_text, amount_source = _line_amount_for_label(line, template)
                if amount_source is not None:
                    closing = (_parse_amount(amount_text, "balance"), amount_source)
    if closing is not None:
        _one_value([closing, *closings], "closing balance")

    if opening is None or closing is None:
        raise BankParseError("statement is missing opening or closing balance")

    if not rows:
        raise BankParseError("statement template matched but contained no transaction rows")
    if seen_rows != len(rows):
        raise BankParseError("internal row-count mismatch")

    period = _printed_period(pages, template)
    if period is not None and not all(period[0] <= row.date <= period[1] for row in rows):
        raise BankParseError("transaction date is outside the printed statement period")

    page_blocks: set[tuple[tuple[object, ...], ...]] = set()
    for page in pages:
        block = tuple(
            (r.date, r.description, r.reference, r.debit, r.credit, r.balance)
            for r in rows
            if r.page == page.page_number
        )
        if block and block in page_blocks:
            raise BankParseError(f"page {page.page_number} repeats an earlier page")
        page_blocks.add(block)

    for previous, current_row in zip(rows[:-1], rows[1:], strict=True):
        if current_row.date < previous.date:
            raise BankParseError("transaction dates are not in non-decreasing order")

    # Rebuild the chain per page. A page's opening balance is the previous
    # page's last balance, not the statement opening.
    rows_by_page: dict[int, list[BankRow]] = {}
    for row in rows:
        rows_by_page.setdefault(row.page, []).append(row)
    expected = opening[0]
    for page_number in sorted(rows_by_page):
        if page_number == 1:
            expected = opening[0]
        else:
            prior_rows = [row for row in rows if row.page < page_number]
            expected = prior_rows[-1].balance if prior_rows else opening[0]
        for row in rows_by_page[page_number]:
            expected = (
                expected
                + (row.credit if row.credit is not None else Decimal("0.00"))
                - (row.debit if row.debit is not None else Decimal("0.00"))
            )
            if row.balance != expected:
                raise BankParseError(
                    f"balance chain mismatch at row {row.n}: "
                    f"expected {expected}, found {row.balance}"
                )
            expected = row.balance
    if closing[0] != rows[-1].balance:
        raise BankParseError("closing balance does not match the last row")

    if template.total_debit_labels or template.total_credit_labels:
        printed_blocks = _find_printed_totals(pages, template)
        if not printed_blocks:
            raise BankParseError("printed totals are missing")
        computed_debits = money.total(row.debit for row in rows if row.debit is not None)
        computed_credits = money.total(row.credit for row in rows if row.credit is not None)
        computed_totals = (computed_debits, computed_credits)
        if not any(block == computed_totals for block in printed_blocks):
            sum_debits = sum((block[0] for block in printed_blocks), Decimal("0.00"))
            sum_credits = sum((block[1] for block in printed_blocks), Decimal("0.00"))
            if (sum_debits, sum_credits) != computed_totals:
                raise BankParseError("printed totals mismatch")

    return tuple(rows), opening, closing


def parse_pages(
    pages: Sequence[PageExtraction],
    *,
    input_sha256: str,
    page_count: int,
    templates: TemplateRegistry = DEFAULT_TEMPLATES,
) -> ParseResult:
    """Parse a complete page sequence, or return an explicit UNKNOWN_LAYOUT result."""

    if not pages:
        raise BankParseError("no pages to parse")
    if page_count != len(pages):
        raise BankParseError("page count does not match page sequence")
    template = templates.detect(pages)
    if template is None:
        return ParseResult(
            status="UNKNOWN_LAYOUT",
            input_sha256=input_sha256,
            page_count=page_count,
        )
    rows, (opening, opening_source), (closing, closing_source) = _parse_pages(pages, template)
    return ParseResult(
        status="PARSED",
        input_sha256=input_sha256,
        page_count=page_count,
        layout_id=template.layout_id,
        bank_name=template.bank_names[0],
        opening_balance=opening,
        closing_balance=closing,
        opening_source=opening_source,
        closing_source=closing_source,
        rows=rows,
    )


def parse_pdf(
    pdf_path: Path,
    *,
    password: str | None = None,
    ocr_engine: OcrEngine | None = None,
    templates: TemplateRegistry = DEFAULT_TEMPLATES,
) -> ParseResult:
    """Extract a PDF (native first; OCR unresolved pages only with an engine) and parse it.

    The function is all-or-nothing: any missing opening/closing balance, malformed
    row, date-order problem, unusable page or unavailable/failed OCR engine raises
    ``BankParseError``; it never returns partial rows.
    """

    data = pdf_path.read_bytes()
    input_sha256 = hashlib.sha256(data).hexdigest()
    reader = pypdf.PdfReader(str(pdf_path))
    if reader.is_encrypted:
        if password is None:
            raise BankParseError("password is required for this encrypted PDF")
        if reader.decrypt(password) == 0:
            raise BankParseError("incorrect PDF password")
    page_count = len(reader.pages)
    extraction = extract_pages(
        pdf_path,
        input_sha256=input_sha256,
        expected_page_count=page_count,
        input_size=len(data),
        password=password,
    )
    pages: list[PageExtraction] = []
    for page in extraction.pages:
        # Same rule as the consumption gate: the native text of an OCR page is never
        # trusted, and an unusable page is never quietly replaced.
        if page.decision == "UNUSABLE":
            raise BankParseError(f"page {page.page_number} is unusable")
        unresolved = page.decision == "OCR" and page.reason_code != "ocr_ok"
        if unresolved or not page.text.strip() or not page.words:
            if ocr_engine is None:
                raise BankParseError(
                    "page "
                    f"{page.page_number} has no usable native text and no OCR engine was supplied"
                )
            ref = OcrPageRef(
                input_path=pdf_path,
                input_sha256=input_sha256,
                page_number=page.page_number,
                page_count=page_count,
                page_width=page.page_width,
                page_height=page.page_height,
                page_units=page.page_units,
                page_origin="pdf" if page.page_units == "points" else "image",
            )
            try:
                result = ocr_engine.recognise(ref, OcrOptions(password=password))
            except OcrFailure as exc:
                raise BankParseError(
                    f"OCR failed on page {page.page_number}: {exc.reason_code}"
                ) from exc
            except Exception as exc:
                raise BankParseError(
                    f"OCR failed on page {page.page_number}: engine error"
                ) from exc
            try:
                pages.append(
                    ocr_page_as_extraction(
                        page,
                        result,
                        input_sha256=input_sha256,
                        engine_id=ocr_engine.engine_id,
                        engine_version=ocr_engine.engine_version,
                    )
                )
            except OcrFailure as exc:
                detail = f": {exc.detail}" if exc.detail else ""
                raise BankParseError(
                    f"OCR failed on page {page.page_number}: {exc.reason_code}{detail}"
                ) from exc
            except Exception as exc:
                raise BankParseError(
                    f"OCR failed on page {page.page_number}: engine error"
                ) from exc
        else:
            pages.append(page)
    return parse_pages(
        pages,
        input_sha256=input_sha256,
        page_count=page_count,
        templates=templates,
    )
