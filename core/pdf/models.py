"""Deterministic models for T-009 native PDF word/box extraction and page routing."""

from __future__ import annotations

import math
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
    """Axis-aligned box in integer thousandths of PDF/image points by default.

    Coordinates are integers to keep canonical JSON and hashes deterministic. ``units`` and
    ``origin`` distinguish native PDF points from later OCR image pixels; ``scale`` makes
    the coordinate unit explicit in the serialized payload (1000 means 0.001 units).
    """

    x0: int
    y0: int
    x1: int
    y1: int
    units: Literal["points", "pixels"] = "points"
    origin: Literal["pdf", "image"] = "pdf"
    scale: int = 1000

    def __post_init__(self) -> None:
        if self.x0 >= self.x1 or self.y0 >= self.y1:
            raise ValueError("BBox requires x0 < x1 and y0 < y1")
        if self.units not in ("points", "pixels"):
            raise ValueError("BBox.units must be 'points' or 'pixels'")
        if self.origin not in ("pdf", "image"):
            raise ValueError("BBox.origin must be 'pdf' or 'image'")
        if self.scale <= 0:
            raise ValueError("BBox.scale must be > 0")

    def to_float(self) -> tuple[float, float, float, float]:
        """Return (x0, y0, x1, y1) scaled to the box's units."""
        return (
            self.x0 / self.scale,
            self.y0 / self.scale,
            self.x1 / self.scale,
            self.y1 / self.scale,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "x0": self.x0,
            "y0": self.y0,
            "x1": self.x1,
            "y1": self.y1,
            "units": self.units,
            "origin": self.origin,
            "scale": self.scale,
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
            scale=int(data.get("scale", 1000)),
        )


def _validate_bbox_within_page(
    bbox: BBox,
    page_width: float,
    page_height: float,
    page_units: Literal["points", "pixels"],
) -> None:
    """Reject a word box that is not inside the page rectangle.

    PDFMiner reports rotated pages with swapped width/height and boxes in that rotated
    frame, so page_width/page_height are used exactly as reported; no extra transform is
    applied here.
    """
    if bbox.units != page_units:
        raise ValueError("word bbox units must match page units")
    x0, y0, x1, y1 = bbox.to_float()
    tolerance = 1e-6 * max(1.0, page_width, page_height)
    if (
        x0 < -tolerance
        or y0 < -tolerance
        or x1 > page_width + tolerance
        or y1 > page_height + tolerance
    ):
        raise ValueError("word bbox outside page bounds")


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
    font_name: str | None = None
    font_size: float | None = None
    confidence: float | None = None

    def __post_init__(self) -> None:
        _require_non_empty(self.text, "word.text")
        if not isinstance(self.bbox, BBox):
            raise ValueError("Word.bbox must be a BBox")
        if not isinstance(self.source, SourceRef):
            raise ValueError("Word.source must be a SourceRef")
        if self.font_name is not None:
            if not isinstance(self.font_name, str):
                raise ValueError("Word.font_name must be a string or None")
            if not self.font_name.strip():
                raise ValueError("Word.font_name must not be empty when provided")
        if self.font_size is not None:
            if not isinstance(self.font_size, (int, float)):
                raise ValueError("Word.font_size must be a number or None")
            if self.font_size <= 0:
                raise ValueError("Word.font_size must be > 0 when provided")
        if self.confidence is not None:
            if not isinstance(self.confidence, (int, float)) or isinstance(self.confidence, bool):
                raise ValueError("Word.confidence must be a number or None")
            if not math.isfinite(self.confidence):
                raise ValueError("Word.confidence must be finite")
            if not 0.0 <= self.confidence <= 1.0:
                raise ValueError("Word.confidence must be between 0 and 1")

    def to_dict(self) -> dict[str, Any]:
        result = {
            "text": self.text,
            "bbox": self.bbox.to_dict(),
            "source": self.source.to_dict(),
            "font_name": self.font_name,
            "font_size": self.font_size,
        }
        if self.confidence is not None:
            result["confidence"] = self.confidence
        return result

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Word:
        raw_text = data["text"]
        if not isinstance(raw_text, str):
            raise ValueError("word.text must be a string")
        confidence = data.get("confidence")
        if confidence is not None:
            if not isinstance(confidence, (int, float)) or isinstance(confidence, bool):
                raise ValueError("Word.confidence must be a number or None")
            if not math.isfinite(confidence):
                raise ValueError("Word.confidence must be finite")
            if not 0.0 <= confidence <= 1.0:
                raise ValueError("Word.confidence must be between 0 and 1")
        return cls(
            text=raw_text,
            bbox=BBox.from_dict(data["bbox"]),
            source=SourceRef.from_dict(data["source"]),
            font_name=data.get("font_name"),
            font_size=data.get("font_size"),
            confidence=confidence,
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
    page_units: Literal["points", "pixels"] = "points"
    image_area_ratio: float = 0.0
    dpi: int | None = None

    def __post_init__(self) -> None:
        if self.page_number < 1:
            raise ValueError("PageExtraction.page_number must be >= 1")
        if self.page_width <= 0 or self.page_height <= 0:
            raise ValueError("PageExtraction dimensions must be positive")
        if self.rotation not in (0, 90, 180, 270):
            raise ValueError("PageExtraction.rotation must be 0, 90, 180, or 270")
        if self.page_units not in ("points", "pixels"):
            raise ValueError("PageExtraction.page_units must be 'points' or 'pixels'")
        if not 0.0 <= self.image_area_ratio <= 1.0:
            raise ValueError("PageExtraction.image_area_ratio must be between 0 and 1")
        if self.dpi is not None and (
            not isinstance(self.dpi, int) or isinstance(self.dpi, bool) or self.dpi <= 0
        ):
            raise ValueError("PageExtraction.dpi must be a positive integer or None")
        if self.decision not in ("NATIVE", "OCR", "UNUSABLE"):
            raise ValueError("PageExtraction.decision is invalid")
        _require_non_empty(self.reason_code, "reason_code")
        _require_non_empty(self.engine, "engine")
        _require_non_empty(self.engine_version, "engine_version")
        object.__setattr__(self, "words", tuple(self.words))
        for word in self.words:
            if word.source.page != self.page_number:
                raise ValueError("word source page must match page_number")
            _validate_bbox_within_page(
                word.bbox,
                self.page_width,
                self.page_height,
                self.page_units,
            )

    def to_dict(self) -> dict[str, Any]:
        result = {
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
            "page_units": self.page_units,
            "image_area_ratio": self.image_area_ratio,
        }
        if self.dpi is not None:
            result["dpi"] = self.dpi
        return result

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PageExtraction:
        raw_text = data["text"]
        if not isinstance(raw_text, str):
            raise ValueError("PageExtraction.text must be a string")
        raw_dpi = data.get("dpi")
        if raw_dpi is not None and (
            not isinstance(raw_dpi, int) or isinstance(raw_dpi, bool) or raw_dpi <= 0
        ):
            raise ValueError("PageExtraction.dpi must be a positive integer or None")
        return cls(
            page_number=int(data["page_number"]),
            page_width=float(data["page_width"]),
            page_height=float(data["page_height"]),
            rotation=int(data["rotation"]),
            words=tuple(Word.from_dict(word) for word in data["words"]),
            text=raw_text,
            decision=data["decision"],
            reason_code=str(data["reason_code"]),
            engine=str(data["engine"]),
            engine_version=str(data["engine_version"]),
            page_units=data.get("page_units", "points"),
            image_area_ratio=float(data.get("image_area_ratio", 0.0)),
            dpi=raw_dpi,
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
        for page in self.pages:
            for word in page.words:
                if word.source.input_sha256 != self.input_sha256:
                    raise ValueError(
                        "word source input_sha256 must match ExtractionResult.input_sha256"
                    )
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
