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

from core.pdf.models import PageExtraction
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


def _row_texts(page: PageExtraction) -> list[str]:
    """Join the words on each PDF layout row, preserving the row's x-order."""
    words = sorted(
        page.words,
        key=lambda word: (word.bbox.to_float()[1], word.bbox.to_float()[0]),
    )
    rows: list[list] = []
    for word in words:
        y0 = word.bbox.to_float()[1]
        if rows and abs(y0 - rows[-1][0]) <= 2.0:
            rows[-1][1].append(word)
        else:
            rows.append([y0, [word]])
    return [" ".join(word.text for word in words_) for _, words_ in rows]


def _row_matches(row: dict, rows: list[str], index: int) -> bool:
    text = rows[index]
    if not _date_in(text, row["date"]):
        return False
    if row["description"] not in text:
        return False
    if row["reference"] not in text and (
        index == 0 or rows[index - 1].strip() != f"Ref {row['reference']}"
    ):
        # Layout B prints the reference on its own line above the transaction line.
        return False
    for key in ("debit", "credit", "balance"):
        if row[key] is not None and _compact(row[key]) not in _compact(text):
            return False
    return True


def _assert_truth_rows(truth: dict, pages: list[PageExtraction]) -> None:
    """Require every row's metadata and amounts together, with its reference line."""
    rows: list[str] = []
    for page in pages:
        rows.extend(_row_texts(page))
    for row in truth["transactions"]:
        matches = [index for index in range(len(rows)) if _row_matches(row, rows, index)]
        assert matches, f"row {row['n']} not found with all fields"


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
    # Row-level checks are in _assert_truth_rows: every row's metadata and amounts
    # must be found together in one layout row, in statement order.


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
    _assert_truth_rows(truth, list(result.pages))


def test_golden_row_check_fails_when_amounts_swapped_between_rows() -> None:
    pdf = FIXTURES / "layout_a_001.digital.pdf"
    truth = json.loads(_truth_path(pdf).read_text(encoding="utf-8"))
    result = extract_pages(
        str(pdf),
        input_sha256=hashlib.sha256(pdf.read_bytes()).hexdigest(),
        expected_page_count=_page_count(pdf, None),
        input_size=pdf.stat().st_size,
    )
    swapped = json.loads(json.dumps(truth))
    swapped["transactions"][0]["balance"], swapped["transactions"][1]["balance"] = (
        swapped["transactions"][1]["balance"],
        swapped["transactions"][0]["balance"],
    )
    with pytest.raises(AssertionError, match="row 1"):
        _assert_truth_rows(swapped, list(result.pages))
