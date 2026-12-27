"""T-009 native PDF extraction and page routing.

The package is importable without the optional PDF dependencies. Extraction fails closed
through ``check_pdf_dependencies``; no dependency adoption or pyproject change is implied.
"""

from core.pdf.classify import PageDecisionValue, classify_page
from core.pdf.dependency import REQUIRED_PDF_DEPENDENCIES, check_pdf_dependencies
from core.pdf.extract import PdfExtractor, PdfminerExtractor
from core.pdf.limits import ExtractionLimits, validate_extraction_limits
from core.pdf.models import BBox, ExtractionResult, PageExtraction, SourceRef, Word
from core.pdf.payload import dump_extraction, load_extraction
from core.pdf.pipeline import extract_pages

__all__ = [
    "BBox",
    "ExtractionLimits",
    "ExtractionResult",
    "PageDecisionValue",
    "PageExtraction",
    "PdfExtractor",
    "PdfminerExtractor",
    "REQUIRED_PDF_DEPENDENCIES",
    "SourceRef",
    "Word",
    "check_pdf_dependencies",
    "classify_page",
    "dump_extraction",
    "extract_pages",
    "load_extraction",
    "validate_extraction_limits",
]
