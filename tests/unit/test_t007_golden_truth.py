"""Golden T-007 PDFs against their truth files.

Digital and protected PDFs are extracted and compared to every transaction/header field in
``.truth.json``. Scanned PDFs have no text layer in T-009 (OCR is T-010), so the test
asserts the OCR route and the page count/truth pair; it does not claim OCR text.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date
from pathlib import Path

import pytest
from pypdf import PdfReader

from core.pdf.pipeline import extract_pages

FIXTURES = Path("eval/fixtures/synthetic_bank")


def _truth_path(pdf_path: Path) -> Path:
    name = pdf_path.name
    for suffix in (".protected.pdf", ".digital.pdf", ".scanned.pdf"):
        if name.endswith(suffix):
            return pdf_path.with_name(name[: -len(suffix)] + ".truth.json")
    return pdf_path.with_suffix(".truth.json")


TEST_PASSWORD = "synthetic-test-only"  # noqa: S105 - documented synthetic fixture password


def _page_count(path: Path, password: str | None) -> int:
    reader = PdfReader(str(path))
    if reader.is_encrypted:
        assert password is not None
        assert reader.decrypt(password)
    return len(reader.pages)


def _compact(value: object) -> str:
    return re.sub(r"[,\s]", "", str(value))


def _amount_in(normalized: str, value: object) -> bool:
    return _compact(value) in re.sub(r"[,\s]", "", normalized)


def _date_in(normalized: str, iso: str) -> bool:
    day = date.fromisoformat(iso)
    forms = {
        day.strftime("%d/%m/%Y"),
        day.strftime("%d-%b-%Y"),
        day.strftime("%d %b %Y"),
        day.strftime("%d-%m-%Y"),
        day.strftime("%Y-%m-%d"),
    }
    return any(form in normalized for form in forms)


def _assert_truth_in_text(truth: dict, text: str) -> None:
    normalized = re.sub(r"\s+", " ", text)
    for key in ("marker", "bank_name", "holder_name", "account_number"):
        assert str(truth[key]) in normalized, key
    # These fixtures print INR on layout A but not layout B; the currency is metadata
    # when the statement header does not spell it.
    if "INR" in normalized.upper() or "RS." in normalized.upper():
        assert str(truth["currency"]) in normalized
    for key in ("opening_balance", "closing_balance"):
        assert _amount_in(normalized, truth[key]), key
    assert _date_in(normalized, truth["period_start"])
    assert _date_in(normalized, truth["period_end"])
    # The fixtures do not print total debits/credits; T-012 parser golden tests cover
    # those truth totals. Every printed transaction row is checked below.
    for row in truth["transactions"]:
        assert row["description"] in normalized, row["n"]
        assert row["reference"] in normalized, row["n"]
        assert _date_in(normalized, row["date"]), row["n"]
        for key in ("debit", "credit", "balance"):
            if row[key] is not None:
                assert _amount_in(normalized, row[key]), (row["n"], key)


@pytest.mark.parametrize("pdf_path", sorted(FIXTURES.glob("*.pdf")))
def test_t007_pdf_matches_truth(pdf_path: Path) -> None:
    truth = json.loads(_truth_path(pdf_path).read_text(encoding="utf-8"))
    password = TEST_PASSWORD if pdf_path.name.endswith(".protected.pdf") else None
    result = extract_pages(
        str(pdf_path),
        input_sha256=hashlib.sha256(pdf_path.read_bytes()).hexdigest(),
        expected_page_count=_page_count(pdf_path, password),
        input_size=pdf_path.stat().st_size,
        password=password,
    )
    assert result.page_count == _page_count(pdf_path, password)
    if pdf_path.name.endswith(".scanned.pdf"):
        # T-009 routes scans to OCR; OCR text itself is T-010. The truth file is still
        # the fixture's ground truth and the page count must match the digital twin.
        assert all(page.decision == "OCR" for page in result.pages)
        digital = pdf_path.with_name(pdf_path.name.replace(".scanned.pdf", ".digital.pdf"))
        if digital.exists():
            assert result.page_count == _page_count(digital, None)
        return
    assert all(page.decision == "NATIVE" for page in result.pages)
    _assert_truth_in_text(truth, " ".join(page.text for page in result.pages))
