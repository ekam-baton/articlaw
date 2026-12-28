from __future__ import annotations

import pytest

from core.pdf.errors import OutputLimitExceeded, PageCountMismatch, PdfDependencyUnavailable
from core.pdf.extract import PdfminerExtractor
from core.pdf.limits import ExtractionLimits
from core.pdf.models import ExtractionResult
from core.pdf.pipeline import extract_pages
from tests.support.pdf_fixtures import make_page, make_result


class FakeExtractor:
    def __init__(self, result: ExtractionResult) -> None:
        self.result = result

    def extract(
        self,
        pdf_path: object,
        *,
        input_sha256: str,
        expected_page_count: int,
        input_size: int,
        limits: ExtractionLimits,
        password: str | None = None,
    ) -> ExtractionResult:
        return self.result


def test_pipeline_classifies_native_and_ocr_pending_pages() -> None:
    fake = FakeExtractor(
        make_result(
            make_page(1, words=4, text="Invoice No 12345 total 999.00"),
            make_page(2, words=0, text="", decision="OCR", reason_code="no_text_layer"),
        )
    )
    result = extract_pages(
        "fake.pdf",  # type: ignore[arg-type]
        input_sha256="0" * 64,
        expected_page_count=2,
        input_size=1_000,
        extractor=fake,
    )
    assert result.pages[0].decision == "NATIVE"
    assert result.pages[1].decision == "OCR"
    assert result.pages[1].reason_code == "no_text_layer"


def test_pipeline_passes_classification_limits_to_classifier() -> None:
    # 4 words is NATIVE under the default min_words=3 but OCR under the injected limit.
    # If pipeline.py stops forwarding limits, this test falls back to NATIVE and fails.
    fake = FakeExtractor(make_result(make_page(words=4, text="Invoice No 12345 total 999.00")))
    result = extract_pages(
        "fake.pdf",  # type: ignore[arg-type]
        input_sha256="0" * 64,
        expected_page_count=1,
        input_size=1_000,
        limits=ExtractionLimits(min_words=100),
        extractor=fake,
    )
    assert result.pages[0].decision == "OCR"
    assert result.pages[0].reason_code == "sparse_text_layer"


def test_pipeline_rejects_page_count_mismatch() -> None:
    fake = FakeExtractor(make_result(make_page(1)))
    with pytest.raises(PageCountMismatch):
        extract_pages(
            "fake.pdf",  # type: ignore[arg-type]
            input_sha256="0" * 64,
            expected_page_count=2,
            input_size=1_000,
            extractor=fake,
        )


def test_pipeline_enforces_limits() -> None:
    fake = FakeExtractor(make_result(make_page(words=2)))
    with pytest.raises(OutputLimitExceeded, match="words_per_page"):
        extract_pages(
            "fake.pdf",  # type: ignore[arg-type]
            input_sha256="0" * 64,
            expected_page_count=1,
            input_size=1_000,
            limits=ExtractionLimits(words_per_page_max=1),
            extractor=fake,
        )


def test_pipeline_checks_input_size_before_extraction() -> None:
    fake = FakeExtractor(make_result(make_page()))
    with pytest.raises(OutputLimitExceeded, match="input_bytes"):
        extract_pages(
            "fake.pdf",  # type: ignore[arg-type]
            input_sha256="0" * 64,
            expected_page_count=1,
            input_size=1_001,
            limits=ExtractionLimits(input_bytes_max=1_000),
            extractor=fake,
        )


def test_pipeline_checks_expected_page_count_before_extraction() -> None:
    fake = FakeExtractor(make_result(make_page()))
    with pytest.raises(OutputLimitExceeded, match="expected_page_count"):
        extract_pages(
            "fake.pdf",  # type: ignore[arg-type]
            input_sha256="0" * 64,
            expected_page_count=0,
            input_size=1_000,
            limits=ExtractionLimits(),
            extractor=fake,
        )


def test_extractor_fails_closed_before_reading_when_gate_raises(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pytest.TempPathFactory,
) -> None:
    def fail_gate() -> dict[str, str]:
        raise PdfDependencyUnavailable("PDF dependency gate failed")

    monkeypatch.setattr("core.pdf.extract.check_pdf_dependencies", fail_gate)
    with pytest.raises(PdfDependencyUnavailable, match="gate failed"):
        PdfminerExtractor().extract(
            tmp_path / "missing.pdf",
            input_sha256="0" * 64,
            expected_page_count=1,
            input_size=1_000,
            limits=ExtractionLimits(),
        )
