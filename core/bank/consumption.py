"""T-012 consumption gate for a JobStore extraction.

The gate is the only supported way to feed a stored extraction into the bank parser.
It refuses anything that is not a complete, hash-verified, fully resolved EXTRACTED
job, with no OCR-pending or UNUSABLE page. The parser never accepts a partial or
native-only payload on the strength of page rows alone.
"""

from __future__ import annotations

from core.job_store import ExtractionNotFound, JobStore, JobStoreCorruptError
from core.pdf.payload import load_extraction

from .models import ParseResult
from .parser import BankParseError, parse_pages


class BankConsumptionError(BankParseError):
    """A job is not consumable by T-012; ``reason_code`` is the typed refusal."""

    def __init__(self, reason_code: str, detail: str = "") -> None:
        self.reason_code = reason_code
        super().__init__(detail or reason_code)


def parse_job(store: JobStore, job_id: str) -> ParseResult:
    """Parse a committed extraction, enforcing the T-009 design section 6 gate."""
    try:
        extraction = store.get_extraction(job_id)
    except ExtractionNotFound as exc:
        # CREATED/INGESTED have not been extracted; FAILED has no consumable payload.
        raise BankConsumptionError("JOB_NOT_EXTRACTED", str(exc)) from exc
    except JobStoreCorruptError as exc:
        message = str(exc)
        if "UNUSABLE" in message:
            raise BankConsumptionError("INCOMPLETE_EXTRACTION", message) from exc
        if "payload" in message.lower():
            raise BankConsumptionError("PAYLOAD_NOT_VERIFIED", message) from exc
        raise BankConsumptionError("INCOMPLETE_EXTRACTION", message) from exc

    loaded = load_extraction(extraction.payload, expected_sha256=extraction.payload_sha256)
    for page in loaded.pages:
        if page.decision == "OCR" and page.reason_code == "ocr_pending":
            raise BankConsumptionError(
                "OCR_PENDING",
                f"page {page.page_number} is OCR-pending and is not resolved",
            )
        if page.decision == "UNUSABLE":
            raise BankConsumptionError(
                "INCOMPLETE_EXTRACTION",
                f"page {page.page_number} is unusable",
            )
    return parse_pages(
        loaded.pages,
        input_sha256=extraction.input_sha256,
        page_count=extraction.page_count,
    )
