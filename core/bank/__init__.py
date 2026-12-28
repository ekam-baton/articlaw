"""Deterministic bank-statement parsing (T-012)."""

from .models import BankRow, BankRowSources, ParseResult
from .parser import BankParseError, UnknownLayoutError, parse_pages, parse_pdf
from .templates import DEFAULT_TEMPLATES, LayoutTemplate, TemplateRegistry

__all__ = [
    "BankParseError",
    "BankRow",
    "BankRowSources",
    "DEFAULT_TEMPLATES",
    "LayoutTemplate",
    "ParseResult",
    "TemplateRegistry",
    "UnknownLayoutError",
    "parse_pages",
    "parse_pdf",
]
