"""Strict PDF dependency gate.

T-009 remains unadopted until the owner separately approves pyproject.toml. This gate makes
that state explicit: extraction fails closed unless the exact candidate versions are installed.
"""

from __future__ import annotations

import importlib.metadata
from collections.abc import Mapping

from core.pdf.errors import PdfDependencyUnavailable

REQUIRED_PDF_DEPENDENCIES: Mapping[str, str] = {
    "pdfminer.six": "20260107",
    "charset-normalizer": "3.5.3",
    "cryptography": "51.0.1",
    "cffi": "2.1.1",
    "pycparser": "3.12",
}


def check_pdf_dependencies(
    required: Mapping[str, str] = REQUIRED_PDF_DEPENDENCIES,
) -> dict[str, str]:
    """Return installed versions or raise ``PdfDependencyUnavailable``.

    No degraded mode: a missing or mismatched distribution is a hard failure. The gate is
    called at the start of extraction, not at import time, so importing the package remains
    possible without the optional dependencies.
    """
    problems: list[str] = []
    versions: dict[str, str] = {}
    for name, expected in required.items():
        try:
            actual = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            problems.append(f"{name}: missing (expected {expected})")
            continue
        if actual != expected:
            problems.append(f"{name}: found {actual}, expected {expected}")
            continue
        versions[name] = actual
    if problems:
        raise PdfDependencyUnavailable("PDF dependency gate failed: " + "; ".join(problems))
    return dict(versions)
