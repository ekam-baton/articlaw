"""Lazy pdfminer.six extraction path for T-009.

The dependency gate runs before importing pdfminer. The module can be imported without the
optional dependencies; extraction cannot proceed without them.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any, Protocol, cast

from core.pdf.dependency import check_pdf_dependencies
from core.pdf.errors import PageCountMismatch, PdfExtractionError
from core.pdf.limits import ExtractionLimits
from core.pdf.models import BBox, ExtractionResult, PageExtraction, SourceRef, Word


class PdfExtractor(Protocol):
    def extract(
        self,
        pdf_path: Path,
        *,
        input_sha256: str,
        expected_page_count: int,
        input_size: int,
        limits: ExtractionLimits,
    ) -> ExtractionResult: ...


def _load_pdfminer_api() -> tuple[Any, Any, Any]:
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
    ) -> ExtractionResult:
        versions = check_pdf_dependencies()
        extract_pages, LTChar, LTTextLine = _load_pdfminer_api()

        pages: list[PageExtraction] = []
        try:
            for page_number, layout in enumerate(extract_pages(str(pdf_path)), start=1):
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
                pages.append(
                    PageExtraction(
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
                    )
                )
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
                    )
                )
            current.clear()

        for char in chars:
            if self._char_text(char) == " ":
                flush()
                last = char
                continue
            if (
                last is not None
                and self._same_line(last, char)
                and self._horizontal_gap(last, char)
                <= max(1.0, 0.35 * min(float(last.size), float(char.size)))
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
