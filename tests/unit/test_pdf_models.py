from __future__ import annotations

import pytest

from core.pdf.models import BBox, ExtractionResult, PageExtraction, SourceRef, Word

INPUT_SHA256 = "0" * 64


def _word(
    text: str,
    bbox: BBox,
    page: int = 1,
) -> Word:
    return Word(
        text=text,
        bbox=bbox,
        source=SourceRef(
            input_sha256=INPUT_SHA256,
            page=page,
            origin="NATIVE",
            engine="fake",
            engine_version="1.0",
        ),
    )


def _page(
    words: tuple[Word, ...],
    *,
    page_width: float = 595.0,
    page_height: float = 842.0,
    rotation: int = 0,
    page_units: str = "points",
) -> PageExtraction:
    return PageExtraction(
        page_number=1,
        page_width=page_width,
        page_height=page_height,
        rotation=rotation,
        words=words,
        text=" ".join(word.text for word in words),
        decision="NATIVE",
        reason_code="native_text_layer",
        engine="fake",
        engine_version="1.0",
        page_units=page_units,  # type: ignore[arg-type]
    )


def test_bbox_scale_is_serialized_and_roundtrips() -> None:
    bbox = BBox(0, 0, 1000, 2000, scale=1000)
    data = bbox.to_dict()
    assert data["scale"] == 1000
    assert BBox.from_dict(data) == bbox


def test_word_optional_font_size_roundtrips_and_defaults_to_none() -> None:
    plain = _word("plain", BBox(100_000, 100_000, 300_000, 200_000))
    assert plain.font_name is None
    assert plain.font_size is None

    bold = Word(
        text="bold",
        bbox=BBox(100_000, 100_000, 300_000, 200_000),
        source=plain.source,
        font_name="Helvetica-Bold",
        font_size=12.0,
    )
    data = bold.to_dict()
    assert data["font_name"] == "Helvetica-Bold"
    assert data["font_size"] == 12.0
    assert Word.from_dict(data) == bold


def test_extraction_result_requires_matching_word_source_hashes() -> None:
    page = _page((_word("hello", BBox(100_000, 100_000, 300_000, 200_000)),))
    result = ExtractionResult(
        input_sha256=INPUT_SHA256,
        page_count=1,
        library="fake",
        library_version="1.0",
        pages=(page,),
    )
    assert result.input_sha256 == INPUT_SHA256

    with pytest.raises(ValueError, match="word source input_sha256"):
        ExtractionResult(
            input_sha256="1" * 64,
            page_count=1,
            library="fake",
            library_version="1.0",
            pages=(page,),
        )


def test_bbox_rejects_non_positive_scale() -> None:
    with pytest.raises(ValueError, match="scale"):
        BBox(0, 0, 1, 2, scale=0)


def test_page_extraction_rejects_word_outside_page_bounds() -> None:
    with pytest.raises(ValueError, match="outside page bounds"):
        _page((_word("too wide", BBox(600_000, 100_000, 700_000, 200_000)),))


def test_page_extraction_accepts_rotated_page_within_swapped_bounds() -> None:
    page = _page(
        (_word("inside", BBox(100_000, 100_000, 300_000, 200_000)),),
        page_width=842.0,
        page_height=595.0,
        rotation=90,
    )
    assert page.rotation == 90
    assert page.page_width == 842.0
    assert page.page_height == 595.0


def test_page_extraction_rejects_word_outside_rotated_page_bounds() -> None:
    with pytest.raises(ValueError, match="outside page bounds"):
        _page(
            (_word("too wide", BBox(900_000, 100_000, 1_000_000, 200_000)),),
            page_width=842.0,
            page_height=595.0,
            rotation=90,
        )


def test_page_extraction_rejects_bbox_units_that_do_not_match_page_units() -> None:
    with pytest.raises(ValueError, match="units must match"):
        _page(
            (_word("pixel box", BBox(100_000, 100_000, 300_000, 200_000, units="pixels")),),
            page_units="points",
        )
