"""Deterministic models for T-009 native PDF word/box extraction and page routing."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Final, Literal

_HASH_RE: Final = re.compile(r"^[0-9a-f]{64}$")


def _require_hash(value: str, field_name: str) -> None:
    if not _HASH_RE.fullmatch(value):
        raise ValueError(f"{field_name} must be a lowercase SHA-256 hex digest")


def _require_non_empty(value: str, field_name: str) -> None:
    if not value.strip():
        raise ValueError(f"{field_name} must not be empty")


@dataclass(frozen=True, slots=True)
class BBox:
    """Axis-aligned box in thousandths of PDF/image points.

    Coordinates are integers to keep canonical JSON and hashes deterministic. ``units`` and
    ``origin`` distinguish native PDF points from later OCR image pixels.
    """

    x0: int
    y0: int
    x1: int
    y1: int
    units: Literal["points", "pixels"] = "points"
    origin: Literal["pdf", "image"] = "pdf"

    def __post_init__(self) -> None:
        if self.x0 >= self.x1 or self.y0 >= self.y1:
            raise ValueError("BBox requires x0 < x1 and y0 < y1")
        if self.units not in ("points", "pixels"):
            raise ValueError("BBox.units must be 'points' or 'pixels'")
        if self.origin not in ("pdf", "image"):
            raise ValueError("BBox.origin must be 'pdf' or 'image'")

    def to_dict(self) -> dict[str, Any]:
        return {
            "x0": self.x0,
            "y0": self.y0,
            "x1": self.x1,
            "y1": self.y1,
            "units": self.units,
            "origin": self.origin,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BBox:
        return cls(
            x0=int(data["x0"]),
            y0=int(data["y0"]),
            x1=int(data["x1"]),
            y1=int(data["y1"]),
            units=data.get("units", "points"),
            origin=data.get("origin", "pdf"),
        )


@dataclass(frozen=True, slots=True)
class SourceRef:
    """Provenance for one page/word, without document text or client identifiers."""

    input_sha256: str
    page: int
    origin: Literal["NATIVE", "OCR"]
    engine: str
    engine_version: str

    def __post_init__(self) -> None:
        _require_hash(self.input_sha256, "input_sha256")
        if self.page < 1:
            raise ValueError("SourceRef.page must be >= 1")
        if self.origin not in ("NATIVE", "OCR"):
            raise ValueError("SourceRef.origin must be NATIVE or OCR")
        _require_non_empty(self.engine, "engine")
        _require_non_empty(self.engine_version, "engine_version")

    def to_dict(self) -> dict[str, Any]:
        return {
            "input_sha256": self.input_sha256,
            "page": self.page,
            "origin": self.origin,
            "engine": self.engine,
            "engine_version": self.engine_version,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SourceRef:
        return cls(
            input_sha256=str(data["input_sha256"]),
            page=int(data["page"]),
            origin=data["origin"],
            engine=str(data["engine"]),
            engine_version=str(data["engine_version"]),
        )


@dataclass(frozen=True, slots=True)
class Word:
    text: str
    bbox: BBox
    source: SourceRef

    def __post_init__(self) -> None:
        _require_non_empty(self.text, "word.text")
        if not isinstance(self.bbox, BBox):
            raise ValueError("Word.bbox must be a BBox")
        if not isinstance(self.source, SourceRef):
            raise ValueError("Word.source must be a SourceRef")

    def to_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "bbox": self.bbox.to_dict(),
            "source": self.source.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Word:
        return cls(
            text=str(data["text"]),
            bbox=BBox.from_dict(data["bbox"]),
            source=SourceRef.from_dict(data["source"]),
        )


@dataclass(frozen=True, slots=True)
class PageExtraction:
    page_number: int
    page_width: float
    page_height: float
    rotation: int
    words: tuple[Word, ...]
    text: str
    decision: Literal["NATIVE", "OCR", "UNUSABLE"]
    reason_code: str
    engine: str
    engine_version: str

    def __post_init__(self) -> None:
        if self.page_number < 1:
            raise ValueError("PageExtraction.page_number must be >= 1")
        if self.page_width <= 0 or self.page_height <= 0:
            raise ValueError("PageExtraction dimensions must be positive")
        if self.rotation not in (0, 90, 180, 270):
            raise ValueError("PageExtraction.rotation must be 0, 90, 180, or 270")
        if self.decision not in ("NATIVE", "OCR", "UNUSABLE"):
            raise ValueError("PageExtraction.decision is invalid")
        _require_non_empty(self.reason_code, "reason_code")
        _require_non_empty(self.engine, "engine")
        _require_non_empty(self.engine_version, "engine_version")
        object.__setattr__(self, "words", tuple(self.words))
        for word in self.words:
            if word.source.page != self.page_number:
                raise ValueError("word source page must match page_number")

    def to_dict(self) -> dict[str, Any]:
        return {
            "page_number": self.page_number,
            "page_width": self.page_width,
            "page_height": self.page_height,
            "rotation": self.rotation,
            "words": [word.to_dict() for word in self.words],
            "text": self.text,
            "decision": self.decision,
            "reason_code": self.reason_code,
            "engine": self.engine,
            "engine_version": self.engine_version,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PageExtraction:
        return cls(
            page_number=int(data["page_number"]),
            page_width=float(data["page_width"]),
            page_height=float(data["page_height"]),
            rotation=int(data["rotation"]),
            words=tuple(Word.from_dict(word) for word in data["words"]),
            text=str(data["text"]),
            decision=data["decision"],
            reason_code=str(data["reason_code"]),
            engine=str(data["engine"]),
            engine_version=str(data["engine_version"]),
        )


@dataclass(frozen=True, slots=True)
class ExtractionResult:
    input_sha256: str
    page_count: int
    library: str
    library_version: str
    pages: tuple[PageExtraction, ...]

    def __post_init__(self) -> None:
        _require_hash(self.input_sha256, "input_sha256")
        if self.page_count != len(self.pages):
            raise ValueError("ExtractionResult.page_count must equal len(pages)")
        if [page.page_number for page in self.pages] != list(range(1, len(self.pages) + 1)):
            raise ValueError("ExtractionResult pages must be numbered 1..page_count")
        _require_non_empty(self.library, "library")
        _require_non_empty(self.library_version, "library_version")

    def to_dict(self) -> dict[str, Any]:
        return {
            "input_sha256": self.input_sha256,
            "page_count": self.page_count,
            "library": self.library,
            "library_version": self.library_version,
            "pages": [page.to_dict() for page in self.pages],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ExtractionResult:
        return cls(
            input_sha256=str(data["input_sha256"]),
            page_count=int(data["page_count"]),
            library=str(data["library"]),
            library_version=str(data["library_version"]),
            pages=tuple(PageExtraction.from_dict(page) for page in data["pages"]),
        )
