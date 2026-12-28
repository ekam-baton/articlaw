"""Versioned templates for the synthetic bank-statement layouts.

A template is explicit: bank names, date format, column boundaries and labels. The
parser never guesses a layout; it only accepts an exact template match and explicit
date parsing. This module is data plus a registry, not a parser.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Final

from core.pdf.models import PageExtraction, Word

__all__ = [
    "ColumnSpan",
    "LayoutTemplate",
    "TemplateRegistry",
    "LAYOUT_A",
    "LAYOUT_B",
    "DEFAULT_TEMPLATES",
]


@dataclass(frozen=True, slots=True)
class ColumnSpan:
    """A horizontal column boundary in PDF/image points or pixels."""

    role: str
    x0: float
    x1: float

    def __post_init__(self) -> None:
        if not self.role or not self.role.strip():
            raise ValueError("ColumnSpan.role must not be blank")
        if self.x0 < 0 or self.x1 <= self.x0:
            raise ValueError("ColumnSpan requires 0 <= x0 < x1")

    def contains(self, value: float) -> bool:
        return self.x0 <= value < self.x1


@dataclass(frozen=True, slots=True)
class LayoutTemplate:
    """One deterministic bank layout.

    ``columns`` are the only positions the parser may use. ``opening_labels``,
    ``closing_labels`` and ``carry_labels`` are exact labels found on the statement.
    ``reference_line_prefix`` is used by layouts that put the reference on a second
    narration line instead of a dedicated column.
    """

    layout_id: str
    bank_names: tuple[str, ...]
    date_format: str
    columns: tuple[ColumnSpan, ...]
    opening_labels: tuple[str, ...]
    closing_labels: tuple[str, ...]
    carry_labels: tuple[str, ...] = ()
    total_debit_labels: tuple[str, ...] = ()
    total_credit_labels: tuple[str, ...] = ()
    reference_line_prefix: str | None = None

    def __post_init__(self) -> None:
        if not self.layout_id or not self.layout_id.strip():
            raise ValueError("LayoutTemplate.layout_id must not be blank")
        if not self.bank_names or any(not name for name in self.bank_names):
            raise ValueError("LayoutTemplate.bank_names must be non-empty")
        if not self.columns:
            raise ValueError("LayoutTemplate.columns must not be empty")
        roles = {column.role for column in self.columns}
        required = {"date", "description", "reference", "debit", "credit", "balance"}
        missing = required - roles
        if missing:
            raise ValueError(f"LayoutTemplate missing columns: {sorted(missing)}")
        if len(roles) != len(self.columns):
            raise ValueError("LayoutTemplate.column roles must be unique")
        if not self.date_format:
            raise ValueError("LayoutTemplate.date_format must not be blank")
        if not self.opening_labels:
            raise ValueError("LayoutTemplate.opening_labels must not be empty")
        if not self.closing_labels:
            raise ValueError("LayoutTemplate.closing_labels must not be empty")

    def column(self, role: str) -> ColumnSpan:
        for column in self.columns:
            if column.role == role:
                return column
        raise KeyError(f"no column role {role!r}")

    def words_in(self, words: Sequence[Word], role: str) -> tuple[Word, ...]:
        """Filter words by column role using the word centre.

        This is deliberately tolerant of words whose bbox crosses a boundary only by
        a few points: the column is chosen by the centre, not by any character rule.
        """

        column = self.column(role)
        selected = []
        for word in words:
            x0, _y0, x1, _y1 = word.bbox.to_float()
            if column.contains((x0 + x1) / 2):
                selected.append(word)
        return tuple(selected)


def _spans(
    *specs: tuple[str, float, float],
) -> tuple[ColumnSpan, ...]:
    return tuple(ColumnSpan(role, x0, x1) for role, x0, x1 in specs)


# Layout A: classic six-column grid, dd/mm/yyyy, Indian grouping.
LAYOUT_A: Final = LayoutTemplate(
    layout_id="layout_a",
    bank_names=("Northwind Example Bank (fictional)",),
    date_format="%d/%m/%Y",
    columns=_spans(
        ("date", 40, 100),
        ("description", 100, 255),
        ("reference", 255, 325),
        ("debit", 325, 395),
        ("credit", 395, 465),
        ("balance", 465, 555),
    ),
    opening_labels=("Opening Balance", "Opening balance"),
    closing_labels=("Closing Balance", "Closing balance"),
    carry_labels=("Brought forward", "Carried forward"),
)

# Layout B: summary box, wrapped particulars, dd-Mon-yyyy, western grouping.
# The reference lives on a second line in the description column ("Ref <id>").
LAYOUT_B: Final = LayoutTemplate(
    layout_id="layout_b",
    bank_names=("Lumen Demo Co-operative Bank (fictional)",),
    date_format="%d-%b-%Y",
    columns=_spans(
        ("date", 42, 112),
        ("description", 112, 300),
        ("reference", 112, 300),
        ("credit", 300, 410),
        ("debit", 410, 510),
        ("balance", 510, 565),
    ),
    opening_labels=("Opening balance", "Opening Balance"),
    closing_labels=("Closing balance", "Closing Balance"),
    carry_labels=(),
    total_debit_labels=("Total debits",),
    total_credit_labels=("Total credits",),
    reference_line_prefix="Ref",
)


class TemplateRegistry:
    """Exact template registry. Unknown banks return ``None``; no fuzzy fallback."""

    def __init__(self, templates: Iterable[LayoutTemplate] = ()) -> None:
        self._templates = tuple(templates)
        self._by_bank: dict[str, LayoutTemplate] = {}
        for template in self._templates:
            for bank in template.bank_names:
                existing = self._by_bank.get(bank)
                if existing is not None and existing is not template:
                    raise ValueError(f"bank name mapped to multiple templates: {bank!r}")
                self._by_bank[bank] = template

    def register(self, template: LayoutTemplate) -> LayoutTemplate:
        for bank in template.bank_names:
            existing = self._by_bank.get(bank)
            if existing is not None and existing is not template:
                raise ValueError(f"bank name mapped to multiple templates: {bank!r}")
        for bank in template.bank_names:
            self._by_bank[bank] = template
        if template not in self._templates:
            object.__setattr__(self, "_templates", self._templates + (template,))
        return template

    def get(self, layout_id: str) -> LayoutTemplate | None:
        for template in self._templates:
            if template.layout_id == layout_id:
                return template
        return None

    def detect(self, pages: Sequence[PageExtraction]) -> LayoutTemplate | None:
        """Return the template whose exact bank name appears in the extracted text.

        Detection is exact and case-sensitive. A bank name in a footer/narration is
        not a layout match; the header must contain it. The caller can inspect the
        result and reject ambiguous layouts. This function has no fuzzy/fallback path.
        """

        text = "\n".join(page.text for page in pages)
        matches = [
            template
            for template in self._templates
            if any(bank in text for bank in template.bank_names)
        ]
        if len(matches) == 1:
            return matches[0]
        return None


DEFAULT_TEMPLATES: Final = TemplateRegistry((LAYOUT_A, LAYOUT_B))
