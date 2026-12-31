"""OCR page models, errors and the engine contract.

The OCR output is untrusted data: it is never executed or interpreted as instructions.
Every OCR value carries an explicit origin, engine id/version and a box with units/origin.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol, runtime_checkable

from core.pdf.models import BBox, PageExtraction, SourceRef, Word

EngineAvailability = Literal["INSTALLED", "MODEL_MISSING", "NOT_INSTALLED", "UNSUPPORTED"]
_OcrOrigin = Literal["OCR"]
Units = Literal["points", "pixels"]
PageOrigin = Literal["pdf", "image"]


class OcrFailure(Exception):
    """A typed OCR failure with an optional install hint and page/engine context."""

    def __init__(
        self,
        reason_code: str,
        *,
        page_number: int | None = None,
        engine_id: str | None = None,
        install_hint: str | None = None,
        detail: str | None = None,
    ) -> None:
        self.reason_code = reason_code
        self.page_number = page_number
        self.engine_id = engine_id
        self.install_hint = install_hint
        self.detail = detail
        suffix = f" (page {page_number})" if page_number is not None else ""
        super().__init__(f"{reason_code}{suffix}")


@dataclass(frozen=True, slots=True)
class OcrPageRef:
    """A single input page. The engine reads the page itself; it does not receive native text."""

    input_path: Path
    input_sha256: str
    page_number: int
    page_count: int
    page_width: float
    page_height: float
    page_units: Units
    page_origin: PageOrigin

    def __post_init__(self) -> None:
        if not isinstance(self.input_path, Path):
            raise ValueError("input_path must be a Path")
        valid_digest = len(self.input_sha256) == 64 and all(
            c in "0123456789abcdef" for c in self.input_sha256
        )
        if not valid_digest:
            raise ValueError("input_sha256 must be a lowercase SHA-256 hex digest")
        if self.page_number < 1 or self.page_number > self.page_count:
            raise ValueError("page_number must be in 1..page_count")
        if not isinstance(self.page_width, (int, float)) or not math.isfinite(self.page_width):
            raise ValueError("page width must be finite")
        if not isinstance(self.page_height, (int, float)) or not math.isfinite(self.page_height):
            raise ValueError("page height must be finite")
        if self.page_width <= 0 or self.page_height <= 0:
            raise ValueError("page dimensions must be positive")
        if self.page_units not in ("points", "pixels"):
            raise ValueError("page units must be 'points' or 'pixels'")
        if self.page_origin not in ("pdf", "image"):
            raise ValueError("page origin must be 'pdf' or 'image'")


@dataclass(frozen=True, slots=True)
class OcrOptions:
    """Engine options. A password, when present, is passed to a subprocess engine on stdin only."""

    dpi: int = 200
    languages: tuple[str, ...] = ()
    password: str | None = None

    def __post_init__(self) -> None:
        if self.dpi <= 0:
            raise ValueError("dpi must be positive")
        if any(not isinstance(language, str) or not language for language in self.languages):
            raise ValueError("languages must be non-empty strings")

    def __repr__(self) -> str:
        password = "<redacted>" if self.password is not None else None
        return f"OcrOptions(dpi={self.dpi!r}, languages={self.languages!r}, password={password!r})"


@dataclass(frozen=True, slots=True)
class OcrLine:
    """One OCR line: text, a box with units/origin, confidence and OCR provenance."""

    text: str
    bbox: BBox
    confidence: float | None = None
    origin: _OcrOrigin = "OCR"
    engine_id: str = ""
    engine_version: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.text, str) or not self.text.strip():
            raise ValueError("OCR line text must not be empty")
        if not isinstance(self.bbox, BBox):
            raise ValueError("OCR line bbox must be a BBox")
        if self.origin != "OCR":
            raise ValueError("OCR line origin must be OCR")
        if not self.engine_id or not self.engine_version:
            raise ValueError("OCR line needs engine_id and engine_version")
        if self.confidence is not None:
            if not isinstance(self.confidence, (int, float)) or not math.isfinite(self.confidence):
                raise ValueError("OCR confidence must be a finite number")
            if not 0.0 <= self.confidence <= 1.0:
                raise ValueError("OCR confidence must be between 0 and 1")


@dataclass(frozen=True, slots=True)
class OcrPageResult:
    """A complete OCR result for one page, with per-line boxes and page geometry."""

    page_number: int
    page_width: float
    page_height: float
    page_units: Units
    page_origin: PageOrigin
    lines: tuple[OcrLine, ...]
    text: str
    engine_id: str
    engine_version: str
    warnings: tuple[str, ...] = ()
    dpi: int | None = None

    def __post_init__(self) -> None:
        if self.page_number < 1:
            raise ValueError("OcrPageResult.page_number must be >= 1")
        if not isinstance(self.page_width, (int, float)) or not math.isfinite(self.page_width):
            raise ValueError("OCR page width must be finite")
        if not isinstance(self.page_height, (int, float)) or not math.isfinite(self.page_height):
            raise ValueError("OCR page height must be finite")
        if self.page_width <= 0 or self.page_height <= 0:
            raise ValueError("OCR page dimensions must be positive")
        if self.page_units not in ("points", "pixels"):
            raise ValueError("OCR page units must be 'points' or 'pixels'")
        if self.page_origin not in ("pdf", "image"):
            raise ValueError("OCR page origin must be 'pdf' or 'image'")
        if not self.engine_id or not self.engine_version:
            raise ValueError("OCR page needs engine_id and engine_version")
        if self.dpi is not None and (
            not isinstance(self.dpi, int) or isinstance(self.dpi, bool) or self.dpi <= 0
        ):
            raise ValueError("OCR page dpi must be a positive integer")
        if not isinstance(self.text, str):
            raise ValueError("OCR page text must be a string")
        object.__setattr__(self, "lines", tuple(self.lines))
        object.__setattr__(self, "warnings", tuple(self.warnings))
        for line in self.lines:
            if line.bbox.units != self.page_units or line.bbox.origin != self.page_origin:
                raise ValueError("OCR line box units/origin must match the page")
            if line.engine_id != self.engine_id or line.engine_version != self.engine_version:
                raise ValueError("OCR line engine id/version must match the page")

    @property
    def words(self) -> tuple[OcrLine, ...]:
        """The OCR values; each line is one value with a box."""
        return self.lines

    def to_dict(self) -> dict[str, object]:
        result: dict[str, object] = {
            "page_number": self.page_number,
            "page_width": self.page_width,
            "page_height": self.page_height,
            "page_units": self.page_units,
            "page_origin": self.page_origin,
            "lines": [
                {
                    "text": line.text,
                    "bbox": line.bbox.to_dict(),
                    "confidence": line.confidence,
                    "origin": line.origin,
                    "engine_id": line.engine_id,
                    "engine_version": line.engine_version,
                }
                for line in self.lines
            ],
            "text": self.text,
            "engine_id": self.engine_id,
            "engine_version": self.engine_version,
            "warnings": list(self.warnings),
        }
        if self.dpi is not None:
            result["dpi"] = self.dpi
        return result

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> OcrPageResult:
        raw_lines = data.get("lines")
        if not isinstance(raw_lines, list):
            raise ValueError("OCR result lines must be a list")
        lines: list[OcrLine] = []
        for raw in raw_lines:
            if not isinstance(raw, dict):
                raise ValueError("OCR result line must be an object")
            bbox = raw.get("bbox")
            if not isinstance(bbox, dict):
                raise ValueError("OCR result line bbox must be an object")
            confidence = raw.get("confidence")
            origin_value = raw.get("origin", "OCR")
            if origin_value != "OCR":
                raise ValueError("OCR line origin must be OCR")
            raw_text = raw.get("text")
            if not isinstance(raw_text, str):
                raise ValueError("OCR line text must be a string")
            lines.append(
                OcrLine(
                    text=raw_text,
                    bbox=BBox.from_dict(bbox),
                    confidence=None if confidence is None else float(confidence),
                    origin="OCR",
                    engine_id=str(raw.get("engine_id", "")),
                    engine_version=str(raw.get("engine_version", "")),
                )
            )
        page_number_value = data["page_number"]
        page_width_value = data["page_width"]
        page_height_value = data["page_height"]
        page_units_value = data["page_units"]
        page_origin_value = data["page_origin"]
        text_value = data["text"]
        engine_id_value = data["engine_id"]
        engine_version_value = data["engine_version"]
        warnings_value = data.get("warnings")
        if warnings_value is None:
            warnings_value = []
        dpi_value = data.get("dpi")
        if dpi_value is not None and (
            not isinstance(dpi_value, int) or isinstance(dpi_value, bool) or dpi_value <= 0
        ):
            raise ValueError("OCR result dpi must be a positive integer")
        if not isinstance(page_number_value, int):
            raise ValueError("OCR result page_number must be an integer")
        if not isinstance(page_width_value, (int, float)):
            raise ValueError("OCR result page_width must be a number")
        if not isinstance(page_height_value, (int, float)):
            raise ValueError("OCR result page_height must be a number")
        if page_units_value not in ("points", "pixels"):
            raise ValueError("OCR result page_units is invalid")
        if page_origin_value not in ("pdf", "image"):
            raise ValueError("OCR result page_origin is invalid")
        if not isinstance(text_value, str):
            raise ValueError("OCR result text must be a string")
        if not isinstance(engine_id_value, str) or not engine_id_value:
            raise ValueError("OCR result engine_id is invalid")
        if not isinstance(engine_version_value, str) or not engine_version_value:
            raise ValueError("OCR result engine_version is invalid")
        if not isinstance(warnings_value, list):
            raise ValueError("OCR result warnings must be a list")
        return cls(
            page_number=page_number_value,
            page_width=float(page_width_value),
            page_height=float(page_height_value),
            page_units=page_units_value,
            page_origin=page_origin_value,
            lines=tuple(lines),
            text=text_value,
            engine_id=engine_id_value,
            engine_version=engine_version_value,
            warnings=tuple(str(w) for w in warnings_value),
            dpi=dpi_value,
        )


def validate_ocr_result(
    page: PageExtraction,
    result: OcrPageResult,
    engine_id: str,
    engine_version: str,
) -> None:
    """Reject engine identity/geometry/box mistakes before they become accepted text.

    Shared by the OCR pipeline and the bank parser so both paths apply the same
    gate to an engine result.
    """

    if result.page_number != page.page_number:
        raise OcrFailure(
            "PAGE_MISMATCH",
            page_number=page.page_number,
            engine_id=engine_id,
            detail=(
                f"The engine returned page {result.page_number} for input page {page.page_number}."
            ),
        )
    if result.engine_id != engine_id or result.engine_version != engine_version:
        raise OcrFailure(
            "MALFORMED",
            page_number=page.page_number,
            engine_id=engine_id,
            detail="The engine returned a different engine identity.",
        )
    if (
        not math.isclose(result.page_width, page.page_width, rel_tol=0.0, abs_tol=1e-9)
        or not math.isclose(result.page_height, page.page_height, rel_tol=0.0, abs_tol=1e-9)
        or result.page_units != page.page_units
        or result.page_origin != ("pdf" if page.page_units == "points" else "image")
    ):
        raise OcrFailure(
            "PAGE_MISMATCH",
            page_number=page.page_number,
            engine_id=engine_id,
            detail="The engine returned page geometry that does not match the input page.",
        )
    if not result.text.strip() or not result.lines:
        raise OcrFailure(
            "EMPTY",
            page_number=page.page_number,
            engine_id=engine_id,
            detail="The OCR engine returned an empty page result.",
        )
    tolerance = 1e-6 * max(1.0, page.page_width, page.page_height)
    for line in result.lines:
        if line.bbox.units != result.page_units or line.bbox.origin != result.page_origin:
            raise OcrFailure(
                "OUT_OF_PAGE_BOX",
                page_number=page.page_number,
                engine_id=engine_id,
                detail="An OCR line box does not use the page units/origin.",
            )
        x0, y0, x1, y1 = line.bbox.to_float()
        if (
            x0 < -tolerance
            or y0 < -tolerance
            or x1 > page.page_width + tolerance
            or y1 > page.page_height + tolerance
        ):
            raise OcrFailure(
                "OUT_OF_PAGE_BOX",
                page_number=page.page_number,
                engine_id=engine_id,
                detail="An OCR line box is outside the page.",
            )


def ocr_page_as_extraction(
    page: PageExtraction,
    result: OcrPageResult,
    *,
    input_sha256: str,
    engine_id: str,
    engine_version: str,
) -> PageExtraction:
    """Validate and convert one OCR result into a ``PageExtraction``."""

    validate_ocr_result(page, result, engine_id, engine_version)
    words = tuple(
        Word(
            text=line.text,
            bbox=line.bbox,
            confidence=line.confidence,
            source=SourceRef(
                input_sha256=input_sha256,
                page=page.page_number,
                origin="OCR",
                engine=engine_id,
                engine_version=engine_version,
            ),
        )
        for line in result.lines
    )
    return PageExtraction(
        page_number=page.page_number,
        page_width=result.page_width,
        page_height=result.page_height,
        rotation=page.rotation,
        words=words,
        text=result.text,
        decision="OCR",
        reason_code="ocr_ok",
        engine=engine_id,
        engine_version=engine_version,
        page_units=result.page_units,
        image_area_ratio=page.image_area_ratio,
        dpi=result.dpi,
    )


@runtime_checkable
class OcrEngine(Protocol):
    """Optional OCR engine contract. Implementations must not execute OCR text."""

    engine_id: str
    engine_version: str

    def availability(self) -> EngineAvailability: ...

    def recognise(self, page: OcrPageRef, options: OcrOptions) -> OcrPageResult: ...


class NullOcrEngine:
    """The default no-engine engine: always NOT_INSTALLED and fails closed."""

    engine_id = "null"
    engine_version = "0"

    def availability(self) -> EngineAvailability:
        return "NOT_INSTALLED"

    def recognise(self, page: OcrPageRef, options: OcrOptions) -> OcrPageResult:
        raise OcrFailure(
            "NOT_INSTALLED",
            page_number=page.page_number,
            engine_id=self.engine_id,
            install_hint=(
                "Install an optional OCR engine (for example the T-011 "
                "OCRia/LiteParse adapter) or use a digital-native job."
            ),
        )


class FakeOcrEngine:
    """Deterministic test engine backed by a digital twin.

    The twin must supply complete text and boxes. It never invents boxes: a missing or
    malformed page or an empty result is a typed failure. truth.json has no boxes; the
    caller supplies the twin's boxes from the digital twin.
    """

    def __init__(
        self,
        pages: dict[int, OcrPageResult],
        *,
        engine_id: str = "fake",
        engine_version: str = "test",
    ) -> None:
        self._pages = {int(page_number): result for page_number, result in pages.items()}
        for page_number, result in self._pages.items():
            if result.page_number != page_number:
                raise ValueError("fake OCR page key must match page_number")
            if not result.text.strip() or not result.lines:
                raise ValueError(f"fake OCR page {page_number} needs text and lines/boxes")
        self.engine_id = engine_id
        self.engine_version = engine_version

    def availability(self) -> EngineAvailability:
        return "INSTALLED"

    def recognise(self, page: OcrPageRef, options: OcrOptions) -> OcrPageResult:
        result = self._pages.get(page.page_number)
        if result is None:
            raise OcrFailure(
                "PAGE_NOT_FOUND",
                page_number=page.page_number,
                engine_id=self.engine_id,
                install_hint="No fake-OCR twin page is available for this page.",
            )
        if result.text.strip() == "" or not result.lines:
            raise OcrFailure(
                "EMPTY",
                page_number=page.page_number,
                engine_id=self.engine_id,
                detail="The fake engine returned an empty OCR result.",
            )
        if (
            not math.isclose(result.page_width, page.page_width, rel_tol=0.0, abs_tol=1e-9)
            or not math.isclose(result.page_height, page.page_height, rel_tol=0.0, abs_tol=1e-9)
            or result.page_units != page.page_units
            or result.page_origin != page.page_origin
        ):
            raise OcrFailure(
                "BOX_INVALID",
                page_number=page.page_number,
                engine_id=self.engine_id,
                detail="Fake OCR page geometry does not match the input page.",
            )
        return result
