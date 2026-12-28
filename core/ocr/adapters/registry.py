"""Lazy registry for the optional OCRia/LiteParse adapter.

Only this registry module may load the optional adapter. The core and the test suite
must not import the adapter directly.
"""

from __future__ import annotations

from collections.abc import Callable

from core.ocr.models import OcrEngine

ENGINE_ID = "liteparse-ocria"


def build_engine() -> OcrEngine:
    """Load the optional adapter on first use; no import-time download."""
    from core.ocr.adapters.liteparse_ocria import LiteParseOcrEngine

    return LiteParseOcrEngine()


def register(registry: dict[str, Callable[[], OcrEngine]]) -> None:
    """Register the optional adapter factory in an existing engine registry."""
    registry[ENGINE_ID] = build_engine
