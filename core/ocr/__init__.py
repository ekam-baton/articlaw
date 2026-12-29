"""T-010 optional OCR abstraction layer.

Importing this package never imports a real OCR dependency. Engines are added lazily through
:class:`core.ocr.registry.EngineRegistry`; the no-engine and fake engines are test doubles.
"""

from core.ocr.models import (
    EngineAvailability,
    FakeOcrEngine,
    NullOcrEngine,
    OcrEngine,
    OcrFailure,
    OcrLine,
    OcrOptions,
    OcrPageRef,
    OcrPageResult,
)
from core.ocr.pipeline import OcrRunResult, run_ocr
from core.ocr.registry import DEFAULT_REGISTRY, EngineRegistry
from core.ocr.runner import SubprocessOcrEngine

__all__ = [
    "DEFAULT_REGISTRY",
    "EngineAvailability",
    "EngineRegistry",
    "FakeOcrEngine",
    "NullOcrEngine",
    "OcrEngine",
    "OcrFailure",
    "OcrLine",
    "OcrOptions",
    "OcrPageRef",
    "OcrPageResult",
    "OcrRunResult",
    "SubprocessOcrEngine",
    "run_ocr",
]
