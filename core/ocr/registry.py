"""Lazy engine registry. No adapter is imported until its engine is requested."""

from __future__ import annotations

from collections.abc import Callable, Mapping

from core.ocr.models import OcrEngine


class EngineRegistry:
    """A process-local registry of named engines.

    Factories are lazy: the adapter module is imported only when ``get`` is called. The
    registry never imports a real OCR dependency at module import time.
    """

    def __init__(self, engines: Mapping[str, Callable[[], OcrEngine]] | None = None) -> None:
        self._factories: dict[str, Callable[[], OcrEngine]] = dict(engines or {})

    def register(self, name: str, factory: Callable[[], OcrEngine]) -> None:
        if not name or not name.strip():
            raise ValueError("engine name must not be empty")
        if not callable(factory):
            raise TypeError("engine factory must be callable")
        self._factories[name] = factory

    def get(self, name: str) -> OcrEngine:
        try:
            factory = self._factories[name]
        except KeyError as exc:
            raise KeyError(f"unknown OCR engine: {name}") from exc
        return factory()

    def available(self) -> tuple[str, ...]:
        return tuple(sorted(self._factories))


DEFAULT_REGISTRY = EngineRegistry()
