from __future__ import annotations

import importlib.metadata
import tomllib
from pathlib import Path

import pytest

from core.pdf.dependency import REQUIRED_PDF_DEPENDENCIES, check_pdf_dependencies
from core.pdf.errors import PdfDependencyUnavailable


def test_gate_accepts_exact_pinned_versions(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        importlib.metadata,
        "version",
        lambda name: REQUIRED_PDF_DEPENDENCIES[name],
    )
    assert check_pdf_dependencies() == dict(REQUIRED_PDF_DEPENDENCIES)


def test_gate_fails_closed_on_missing_distribution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_version(name: str) -> str:
        if name == "pdfminer.six":
            raise importlib.metadata.PackageNotFoundError(name)
        return REQUIRED_PDF_DEPENDENCIES[name]

    monkeypatch.setattr(importlib.metadata, "version", fake_version)
    with pytest.raises(PdfDependencyUnavailable, match="pdfminer.six"):
        check_pdf_dependencies()


def test_gate_fails_closed_on_wrong_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_version(name: str) -> str:
        if name == "pdfminer.six":
            return "20260106"
        return REQUIRED_PDF_DEPENDENCIES[name]

    monkeypatch.setattr(importlib.metadata, "version", fake_version)
    with pytest.raises(PdfDependencyUnavailable, match="pdfminer.six"):
        check_pdf_dependencies()


def test_pyproject_declares_approved_pdf_pins() -> None:
    pyproject = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))
    dependencies = pyproject["project"]["dependencies"]
    assert "pdfminer.six==20260107" in dependencies
    assert "charset-normalizer==3.5.3" in dependencies
