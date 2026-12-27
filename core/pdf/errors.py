"""Errors for T-009 native PDF extraction."""

from __future__ import annotations


class PdfError(Exception):
    """Base class for typed T-009 extraction failures."""


class PdfDependencyUnavailable(PdfError):
    """The pinned PDF extraction dependencies are missing or not at their pinned versions."""


class PdfExtractionError(PdfError):
    """The PDF could not be read or parsed."""


class PageCountMismatch(PdfError):
    """The PDF page count does not match the job's recorded input page count."""


class OutputLimitExceeded(PdfError):
    """An extraction result exceeded a provisional T-009 limit."""

    def __init__(self, limit_name: str, actual: int, maximum: int) -> None:
        self.limit_name = limit_name
        self.actual = actual
        self.maximum = maximum
        super().__init__(f"output limit exceeded: {limit_name} actual={actual} maximum={maximum}")
