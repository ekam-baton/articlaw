"""Deterministic parser for the synthetic bank-statement layouts.

The parser consumes extracted pages (native words or OCR lines), detects an exact
template, and produces rows with a ``SourceRef`` per value. It never executes or
interprets narration text; it only reads text and boxes. Dates are parsed with the
template's explicit format and never guessed.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Literal

import pypdf

from core import money
from core.ocr.models import OcrEngine, OcrFailure, OcrOptions, OcrPageRef, OcrPageResult
from core.pdf.models import BBox, PageExtraction, SourceRef, Word
from core.pdf.pipeline import extract_pages

from .models import BankRow, BankRowSources, ParseResult
from .templates import DEFAULT_TEMPLATES, LayoutTemplate, TemplateRegistry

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
        self.reference = value
        self.reference_source = source

    def set_amount(
        self, role: Literal["debit", "credit", "balance"], text: str, source: SourceRef
    ) -> None:
        value = _parse_amount(text, role)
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
    text = line.text.strip().lower()
    return any(label.lower() in text for label in ("date", "txn date"))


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


def _is_label_balance_line(line: _Line, template: LayoutTemplate, labels: Sequence[str]) -> bool:
    """True for an opening/closing/carry label line with its amount column populated."""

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
    if _description_prefixes(description, labels):
        if credit_amount and balance_amount:
            return False
        return credit_amount or balance_amount
    return balance_amount and not credit_amount and _description_prefixes(credit_text, labels)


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
    return "", None


def _parse_pages(
    pages: Sequence[PageExtraction], template: LayoutTemplate
) -> tuple[tuple[BankRow, ...], Decimal, Decimal]:
    rows: list[BankRow] = []
    opening: tuple[Decimal, SourceRef] | None = None
    closing: tuple[Decimal, SourceRef] | None = None
    current: _RowAccumulator | None = None
    seen_rows = 0

    def flush() -> None:
        nonlocal current, seen_rows
        if current is not None:
            rows.append(_finalize(current, len(rows) + 1))
            seen_rows += 1
            current = None

    for page in pages:
        # A row never spans pages; flush any open row before the next page's header.
        if current is not None:
            rows.append(_finalize(current, len(rows) + 1))
            seen_rows += 1
            current = None
        for line in _build_lines(page):
            date_text, date_source = _line_value(line, template, "date")
            # Fail closed: never skip or merge a line that looks like a transaction.
            if not _has_date(line, template) and _looks_like_transaction(line, template):
                raise BankParseError(
                    f"page {page.page_number} has a transaction line without a readable date"
                )
            if date_text:
                try:
                    parsed_date = _date(date_text, template)
                except BankParseError:
                    # Header/footer/summary lines before the first data row (bank name,
                    # "Date", "Opening Balance", etc.) are not rows. A malformed date
                    # after a row has started is an error, never a skipped row. A
                    # note/footer without any digits in the date column (for example
                    # "Continued on next") is not a date row.
                    if current is None:
                        continue
                    if not any(character.isdigit() for character in date_text):
                        continue
                    raise
                if current is not None:
                    rows.append(_finalize(current, len(rows) + 1))
                    seen_rows += 1
                    current = None
                if date_source is None:
                    raise BankParseError("date value is missing its source")
                current = _RowAccumulator(
                    date=parsed_date, page=page.page_number, date_source=date_source
                )
                current.last_y = line.y0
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

            # A closing/carry/total label ends the data block; flush and ignore the footer.
            if _is_summary_line(line, template):
                flush()
                continue
            if abs(line.y0 - current.last_y) > 40.0:
                # Footer/end-of-statement/notes outside the row's vertical band.
                continue

            # A "Ref ..." line is a reference continuation, not a narration line.
            if template.reference_line_prefix is not None:
                ref_text, ref_source = _line_value(line, template, "description")
                if ref_source is not None and ref_text.strip().upper().startswith(
                    template.reference_line_prefix.upper()
                ):
                    value = ref_text.strip()
                    prefix = template.reference_line_prefix
                    if prefix is not None and value.upper().startswith(prefix.upper()):
                        value = value[len(prefix) :].strip()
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

    flush()

    # Opening/closing labels are matched in the description column and require the
    # amount column; a transaction whose narration mentions a balance is not one.
    for page in pages:
        for line in _build_lines(page):
            if _is_label_balance_line(line, template, template.opening_labels) and opening is None:
                balance_text, balance_source = _line_amount_for_label(line, template)
                if balance_text and balance_source is not None:
                    opening = (_parse_amount(balance_text, "balance"), balance_source)
            if _is_label_balance_line(line, template, template.closing_labels):
                balance_text, balance_source = _line_amount_for_label(line, template)
                if balance_text and balance_source is not None:
                    closing = (_parse_amount(balance_text, "balance"), balance_source)

    if opening is None or closing is None:
        raise BankParseError("statement is missing opening or closing balance")

    if not rows:
        raise BankParseError("statement template matched but contained no transaction rows")
    if seen_rows != len(rows):
        raise BankParseError("internal row-count mismatch")

    for previous, current_row in zip(rows[:-1], rows[1:], strict=True):
        if current_row.date < previous.date:
            raise BankParseError("transaction dates are not in non-decreasing order")

    return tuple(rows), opening[0], closing[0]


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
    rows, opening, closing = _parse_pages(pages, template)
    opening_source = _find_source(pages, template, "opening")
    closing_source = _find_source(pages, template, "closing")
    if opening_source is None or closing_source is None:
        raise BankParseError("opening or closing balance is missing its source")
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


def _find_source(
    pages: Sequence[PageExtraction], template: LayoutTemplate, role: Literal["opening", "closing"]
) -> SourceRef | None:
    labels = template.opening_labels if role == "opening" else template.closing_labels
    for page in pages:
        for line in _build_lines(page):
            text = line.text.lower()
            if not any(label.lower() in text for label in labels):
                continue
            _balance_text, source = _line_amount_for_label(line, template)
            if source is not None:
                return source
    return None


def _ocr_page_as_extraction(
    page: PageExtraction,
    result: OcrPageResult,
    *,
    input_sha256: str,
) -> PageExtraction:
    if result.page_number != page.page_number:
        raise BankParseError(
            f"OCR returned page {result.page_number} for input page {page.page_number}"
        )
    if (
        not math.isclose(result.page_width, page.page_width, rel_tol=0.0, abs_tol=1e-9)
        or not math.isclose(result.page_height, page.page_height, rel_tol=0.0, abs_tol=1e-9)
        or result.page_units != page.page_units
        or result.page_origin != "image"
    ):
        raise BankParseError(
            f"OCR page {result.page_number} geometry does not match the input page"
        )
    if not result.text.strip() or not result.lines:
        raise BankParseError(f"OCR returned no usable text for page {result.page_number}")
    tolerance = 1e-6 * max(1.0, page.page_width, page.page_height)
    for line in result.lines:
        if line.bbox.units != result.page_units or line.bbox.origin != result.page_origin:
            raise BankParseError(
                f"OCR line on page {result.page_number} has the wrong units/origin"
            )
        x0, y0, x1, y1 = line.bbox.to_float()
        if (
            x0 < -tolerance
            or y0 < -tolerance
            or x1 > page.page_width + tolerance
            or y1 > page.page_height + tolerance
        ):
            raise BankParseError(f"OCR line on page {result.page_number} is outside the page")
    words = tuple(
        Word(
            text=line.text,
            bbox=line.bbox,
            source=SourceRef(
                input_sha256=input_sha256,
                page=result.page_number,
                origin="OCR",
                engine=result.engine_id,
                engine_version=result.engine_version,
            ),
        )
        for line in result.lines
    )
    return PageExtraction(
        page_number=result.page_number,
        page_width=result.page_width,
        page_height=result.page_height,
        rotation=0,
        words=words,
        text=result.text,
        decision="OCR",
        reason_code="ocr_ok",
        engine=result.engine_id,
        engine_version=result.engine_version,
        page_units=result.page_units,
        image_area_ratio=0.0,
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
                page_origin="image",
            )
            try:
                result = ocr_engine.recognise(ref, OcrOptions(password=password))
            except OcrFailure as exc:
                raise BankParseError(
                    f"OCR failed on page {page.page_number}: {exc.reason_code}"
                ) from exc
            pages.append(_ocr_page_as_extraction(page, result, input_sha256=input_sha256))
        else:
            pages.append(page)
    return parse_pages(
        pages,
        input_sha256=input_sha256,
        page_count=page_count,
        templates=templates,
    )
