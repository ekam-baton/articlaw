"""Lazy registration for the optional OCRia/LiteParse adapter.

This module is the registry: it is the only place that imports the optional adapter,
and it does so only when an engine is built.
"""

from __future__ import annotations

from core.ocr.models import OcrEngine
from core.ocr.registry import EngineRegistry

ENGINE_ID = "liteparse-ocria"


def _factory() -> OcrEngine:
    from core.ocr.adapters.liteparse_ocria import LiteParseOcrEngine

    return LiteParseOcrEngine()


def register(registry: EngineRegistry) -> None:
    """Register the optional engine in an existing registry."""
    registry.register(ENGINE_ID, _factory)
