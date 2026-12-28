"""Lazy pdfminer.six extraction path for T-009.

The dependency gate runs before importing pdfminer. The module can be imported without the
optional dependencies; extraction cannot proceed without them.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any, Protocol, cast

from core.pdf.classify import _union_area
from core.pdf.dependency import check_pdf_dependencies
from core.pdf.errors import PageCountMismatch, PdfExtractionError
from core.pdf.limits import ExtractionLimits, enforce_page_budget, validate_extraction_budget
from core.pdf.models import BBox, ExtractionResult, PageExtraction, SourceRef, Word


def _image_area_ratio(
    layout: Any,
    page_width: float,
    page_height: float,
    image_type: type,
) -> float:
    """Union area of image XObjects divided by the page area, capped at 1.0."""
    if page_width <= 0 or page_height <= 0:
        return 0.0
    images: list[Any] = []

    def walk(obj: Any) -> None:
        if isinstance(obj, image_type):
            images.append(obj)
            return
        if isinstance(obj, (list, tuple)):
            for child in obj:
                walk(child)
            return
        try:
            children = iter(obj)
        except TypeError:
            return
        for child in children:
            walk(child)

    walk(layout)
    rects: list[tuple[float, float, float, float]] = []
    for image in images:
        bbox = getattr(image, "bbox", None)
        if bbox is None:
            continue
        x0, y0, x1, y1 = (float(value) for value in bbox)
        x0 = max(0.0, min(x0, page_width))
        y0 = max(0.0, min(y0, page_height))
        x1 = max(0.0, min(x1, page_width))
        y1 = max(0.0, min(y1, page_height))
        if x1 > x0 and y1 > y0:
            rects.append((x0, y0, x1, y1))
    return min(1.0, _union_area(rects) / (page_width * page_height))


class PdfExtractor(Protocol):
    def extract(
        self,
        pdf_path: Path,
        *,
        input_sha256: str,
        expected_page_count: int,
        input_size: int,
        limits: ExtractionLimits,
        password: str | None = None,
    ) -> ExtractionResult: ...


def _load_pdfminer_api() -> tuple[Any, Any, Any, Any]:
    """Load pdfminer lazily without requiring stubs when the package is unadopted."""
    try:
        import importlib

        high_level = cast(Any, importlib.import_module("pdfminer.high_level"))
        layout = cast(Any, importlib.import_module("pdfminer.layout"))
    except Exception as exc:  # pragma: no cover - dependency gate should catch this first
        raise PdfExtractionError("pdfminer import failed") from exc
    return (
        high_level.extract_pages,
        layout.LTChar,
        layout.LTTextLine,
        layout.LTImage,
    )


class PdfminerExtractor:
    library = "pdfminer.six"

    def extract(
        self,
        pdf_path: Path,
        *,
        input_sha256: str,
        expected_page_count: int,
        input_size: int,
        limits: ExtractionLimits,
        password: str | None = None,
    ) -> ExtractionResult:
        """Extract and incrementally enforce page/output caps.

        Input size and expected page count are checked before parsing. Per-page word,
        per-page payload, and cumulative word/character/payload counters are checked as
        each page is produced. These counters do not bound parser memory or CPU. The T-009
        supervisor runs the parser in a separate worker process and kills it on a wall-clock
        deadline; that gives crash isolation and a timeout boundary, but no memory cap or
        network isolation, so the parser is not a sandbox.
        """
        versions = check_pdf_dependencies()
        validate_extraction_budget(input_size, expected_page_count, limits)
        extract_pages, LTChar, LTTextLine, LTImage = _load_pdfminer_api()

        pages: list[PageExtraction] = []
        totals: tuple[int, int, int] = (0, 0, 0)
        try:
            for page_number, layout in enumerate(
                extract_pages(str(pdf_path), password=password or ""), start=1
            ):
                if page_number > expected_page_count:
                    raise PageCountMismatch(
                        f"PDF has more pages than the job input: expected {expected_page_count}"
                    )
                chars = list(self._iter_chars(layout, LTChar, LTTextLine))
                words = self._words_from_chars(
                    chars,
                    input_sha256=input_sha256,
                    page=page_number,
                    engine_version=versions["pdfminer.six"],
                )
                text = " ".join(word.text for word in words)
                page = PageExtraction(
                    page_number=page_number,
                    page_width=round(float(layout.width), 3),
                    page_height=round(float(layout.height), 3),
                    rotation=int(layout.rotate),
                    words=words,
                    text=text,
                    decision="NATIVE",
                    reason_code="pdfminer_text_layer",
                    engine="pdfminer.six",
                    engine_version=versions["pdfminer.six"],
                    image_area_ratio=_image_area_ratio(
                        layout, float(layout.width), float(layout.height), LTImage
                    ),
                )
                totals = enforce_page_budget(page, totals, limits)
                pages.append(page)
        except PageCountMismatch:
            raise
        except Exception as exc:
            raise PdfExtractionError("pdfminer extraction failed") from exc

        if len(pages) != expected_page_count:
            raise PageCountMismatch(
                f"PDF page count {len(pages)} does not match job input {expected_page_count}"
            )
        return ExtractionResult(
            input_sha256=input_sha256,
            page_count=len(pages),
            library=self.library,
            library_version=versions["pdfminer.six"],
            pages=tuple(pages),
        )

    def _iter_chars(self, obj: Any, char_type: type[Any], line_type: type[Any]) -> Iterator[Any]:
        if isinstance(obj, char_type):
            yield obj
            return
        if isinstance(obj, line_type):
            for char in obj:
                if isinstance(char, char_type):
                    yield char
            return
        if isinstance(obj, (list, tuple)):
            for child in obj:
                yield from self._iter_chars(child, char_type, line_type)
            return
        try:
            children = iter(obj)
        except TypeError:
            return
        for child in children:
            yield from self._iter_chars(child, char_type, line_type)

    def _words_from_chars(
        self,
        chars: list[Any],
        *,
        input_sha256: str,
        page: int,
        engine_version: str,
    ) -> tuple[Word, ...]:
        words: list[Word] = []
        current: list[Any] = []
        last: Any | None = None

        def flush() -> None:
            if not current:
                return
            text = "".join(self._char_text(char) for char in current)
            if text.strip():
                font_name, font_size = self._font_style(current)
                words.append(
                    Word(
                        text=text,
                        bbox=self._bbox_union(current),
                        source=SourceRef(
                            input_sha256=input_sha256,
                            page=page,
                            origin="NATIVE",
                            engine="pdfminer.six",
                            engine_version=engine_version,
                        ),
                        font_name=font_name,
                        font_size=font_size,
                    )
                )
            current.clear()

        for char in chars:
            if self._char_text(char) == " ":
                flush()
                last = char
                continue
            if last is not None and (
                self._same_line(last, char)
                and self._horizontal_gap(last, char)
                <= max(1.0, 0.35 * min(float(last.size), float(char.size)))
                or self._same_column(last, char)
            ):
                current.append(char)
            else:
                flush()
                current.append(char)
            last = char
        flush()
        return tuple(words)

    @staticmethod
    def _char_text(char: Any) -> str:
        if hasattr(char, "get_text"):
            return str(char.get_text())
        return str(char.text)

    @staticmethod
    def _same_line(left: Any, right: Any) -> bool:
        tolerance = max(1.0, 0.5 * min(float(left.size), float(right.size)))
        return abs(float(left.y0) - float(right.y0)) <= tolerance

    @staticmethod
    def _same_column(left: Any, right: Any) -> bool:
        """True for vertically stacked characters, e.g. rotated text lines."""
        x_overlap = min(float(left.x1), float(right.x1)) - max(float(left.x0), float(right.x0))
        if x_overlap <= 0:
            return False
        left_cx = (float(left.x0) + float(left.x1)) / 2
        right_cx = (float(right.x0) + float(right.x1)) / 2
        left_cy = (float(left.y0) + float(left.y1)) / 2
        right_cy = (float(right.y0) + float(right.y1)) / 2
        tolerance = max(1.0, 1.25 * min(float(left.size), float(right.size)))
        return abs(left_cx - right_cx) <= tolerance and abs(left_cy - right_cy) <= tolerance

    @staticmethod
    def _horizontal_gap(left: Any, right: Any) -> float:
        return max(0.0, float(right.x0) - float(left.x1))

    @staticmethod
    def _bbox_union(chars: list[Any]) -> BBox:
        x0 = min(float(char.x0) for char in chars)
        y0 = min(float(char.y0) for char in chars)
        x1 = max(float(char.x1) for char in chars)
        y1 = max(float(char.y1) for char in chars)
        return BBox(
            x0=int(round(x0 * 1000)),
            y0=int(round(y0 * 1000)),
            x1=int(round(x1 * 1000)),
            y1=int(round(y1 * 1000)),
            units="points",
            origin="pdf",
        )

    @staticmethod
    def _font_style(chars: list[Any]) -> tuple[str | None, float | None]:
        """Read optional PDFMiner font name/size from the first character in a word."""
        first = chars[0]
        font_name = getattr(first, "fontname", None)
        if not isinstance(font_name, str) or not font_name.strip():
            font_name = None
        font_size = getattr(first, "size", None)
        if font_size is None:
            return font_name, None
        try:
            size = float(font_size)
        except (TypeError, ValueError):
            return font_name, None
        if size <= 0:
            return font_name, None
        return font_name, size
