"""T-012 must fail closed: unresolved OCR pages and damaged rows are never accepted."""

from __future__ import annotations

import dataclasses
import hashlib
from pathlib import Path

import pytest
from pypdf import PdfReader

from core.bank.consumption import BankConsumptionError, parse_job
from core.bank.parser import BankParseError, parse_pages, parse_pdf
from core.pdf.models import PageExtraction
from core.pdf.pipeline import extract_pages
from tests.unit.test_bank_consumption import FIXTURE, _commit_result
from tests.unit.test_bank_statement import SHA, _page_a

# Reason codes that T-009 (core/pdf/classify.py) really gives to OCR pages.
REAL_OCR_REASONS = (
    "no_text_layer",
    "mostly_image_little_text",
    "sparse_text_layer",
    "low_text_coverage",
    "cid_text_layer",
    "replacement_character",
    "private_use_character",
    "garbled_text_layer",
)


def _fixture_extraction() -> tuple[bytes, object]:
    data = FIXTURE.read_bytes()
    result = extract_pages(
        FIXTURE,
        input_sha256=hashlib.sha256(data).hexdigest(),
        expected_page_count=len(PdfReader(str(FIXTURE)).pages),
        input_size=len(data),
    )
    return data, result


@pytest.mark.parametrize("reason", REAL_OCR_REASONS)
def test_gate_refuses_every_unresolved_ocr_reason(tmp_path: Path, reason: str) -> None:
    data, result = _fixture_extraction()
    pages = list(result.pages)
    pages[0] = dataclasses.replace(pages[0], decision="OCR", reason_code=reason)
    store, job_id = _commit_result(tmp_path, data, dataclasses.replace(result, pages=tuple(pages)))

    with pytest.raises(BankConsumptionError) as excinfo:
        parse_job(store, job_id)

    assert excinfo.value.reason_code == "OCR_PENDING"


def _rows() -> list[dict[str, str]]:
    return [
        {
            "date": "01/01/2026",
            "description": "SYNTH ONE",
            "reference": "SYN000001",
            "debit": "100.00",
            "balance": "900.00",
        },
        {
            "date": "02/01/2026",
            "description": "SYNTH TWO",
            "reference": "SYN000002",
            "credit": "50.00",
            "balance": "950.00",
        },
    ]


def _parse(page: PageExtraction) -> object:
    return parse_pages([page], input_sha256=SHA, page_count=1)


@pytest.mark.parametrize("damaged", ["94/02/2026", "O1/01/2026", ""])
@pytest.mark.parametrize("index", [0, 1])
def test_row_with_damaged_date_is_never_dropped_or_merged(damaged: str, index: int) -> None:
    rows = _rows()
    rows[index]["date"] = damaged or "x"
    page = _page_a(rows, "1,000.00", "950.00")
    if not damaged:  # the date word was lost altogether
        page = dataclasses.replace(page, words=tuple(w for w in page.words if w.text != "x"))

    with pytest.raises(BankParseError):
        _parse(page)


def test_damaged_date_with_damaged_balance_is_not_dropped() -> None:
    rows = _rows()
    rows[0]["date"] = "94/02/2026"
    rows[0]["balance"] = "9OO.OO"

    with pytest.raises(BankParseError):
        _parse(_page_a(rows, "1,000.00", "950.00"))


def test_parse_pdf_does_not_parse_native_text_of_an_ocr_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import core.bank.parser as parser

    real = parser.extract_pages

    def garbled(*args: object, **kwargs: object) -> object:
        result = real(*args, **kwargs)
        pages = list(result.pages)
        pages[0] = dataclasses.replace(pages[0], decision="OCR", reason_code="garbled_text_layer")
        return dataclasses.replace(result, pages=tuple(pages))

    monkeypatch.setattr(parser, "extract_pages", garbled)

    with pytest.raises(BankParseError):
        parse_pdf(FIXTURE)
