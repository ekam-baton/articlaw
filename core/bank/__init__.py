"""Deterministic bank-statement parsing (T-012)."""

from .consumption import BankConsumptionError, parse_job
from .models import BankRow, BankRowSources, ParseResult
from .parser import BankParseError, UnknownLayoutError, parse_pages, parse_pdf
from .templates import DEFAULT_TEMPLATES, LayoutTemplate, TemplateRegistry

__all__ = [
    "BankParseError",
    "BankConsumptionError",
    "BankRow",
    "BankRowSources",
    "DEFAULT_TEMPLATES",
    "LayoutTemplate",
    "ParseResult",
    "TemplateRegistry",
    "UnknownLayoutError",
    "parse_job",
    "parse_pages",
    "parse_pdf",
]
