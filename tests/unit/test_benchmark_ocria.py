"""Tests for the manual T-011 benchmark harness (no real LiteParse/model)."""

from __future__ import annotations

import importlib.util
import json
import types
from pathlib import Path

from pypdf import PdfWriter

REPO = Path(__file__).resolve().parents[2]
BENCH = REPO / "tools" / "benchmark_ocria.py"


def _load():
    spec = importlib.util.spec_from_file_location("benchmark_ocria_under_test", BENCH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _make_pdf(path: Path, pages: int = 2) -> Path:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=612, height=792)
    with path.open("wb") as handle:
        writer.write(handle)
    return path


def test_parse_pages_range_and_all() -> None:
    bench = _load()
    assert bench._parse_pages("1-3,5", 5) == [1, 2, 3, 5]
    assert bench._parse_pages("all", 5) == [1, 2, 3, 4, 5]
    assert bench._parse_pages(None, 2) == [1, 2]
    try:
        bench._parse_pages("0", 5)
    except ValueError:
        pass
    else:
        raise AssertionError("page 0 should be rejected")


def test_page_refs_use_pdf_hash_and_geometry(tmp_path: Path) -> None:
    bench = _load()
    pdf = _make_pdf(tmp_path / "sample.pdf", pages=2)
    refs = bench._page_refs(
        pdf,
        [1, 2],
        units="points",
        origin="pdf",
    )

    assert [ref.page_number for ref in refs] == [1, 2]
    assert all(ref.page_count == 2 for ref in refs)
    assert all(ref.page_width == 612.0 for ref in refs)
    assert all(ref.page_height == 792.0 for ref in refs)
    assert all(ref.page_units == "points" for ref in refs)
    assert all(ref.page_origin == "pdf" for ref in refs)
    assert len({ref.input_sha256 for ref in refs}) == 1
    assert len(refs[0].input_sha256) == 64


def test_benchmark_not_installed_writes_no_output(tmp_path: Path) -> None:
    bench = _load()
    pdf = _make_pdf(tmp_path / "sample.pdf", pages=1)
    output = tmp_path / "benchmark.json"

    result = bench.main(
        [
            "--pdf",
            str(pdf),
            "--output",
            str(output),
            "--repeats",
            "1",
            "--warmup",
            "0",
        ]
    )

    assert result == 1
    assert not output.exists()


def test_benchmark_json_with_fake_engine(
    tmp_path: Path,
    monkeypatch,
) -> None:
    bench = _load()

    class FakeEngine:
        engine_version = "fake-1"
        parse_calls = 0
        init_kwargs: dict[str, object] = {}

        def __init__(self, **kwargs: object) -> None:
            FakeEngine.init_kwargs = kwargs

        def availability(self) -> str:
            return "INSTALLED"

        def parse_batch(
            self,
            pages: object,
            options: object,
            *,
            batch_size: int = 5,
            timeout: float = 120,
            memory_ceiling_mb: int | None = None,
        ) -> object:
            FakeEngine.parse_calls += 1
            page_list = list(pages)  # type: ignore[arg-type]
            return types.SimpleNamespace(pages=tuple(range(len(page_list))))

    monkeypatch.setattr(bench, "LiteParseOcrEngine", FakeEngine)
    pdf = _make_pdf(tmp_path / "sample.pdf", pages=2)
    output = tmp_path / "benchmark.json"

    result = bench.main(
        [
            "--pdf",
            str(pdf),
            "--pages",
            "1-2",
            "--output",
            str(output),
            "--repeats",
            "2",
            "--warmup",
            "0",
            "--in-process",
        ]
    )

    assert result == 0
    assert FakeEngine.parse_calls == 2
    assert FakeEngine.init_kwargs["use_worker"] is False
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["ok"] is True
    assert payload["engine_version"] == "fake-1"
    assert payload["page_count"] == 2
    assert payload["page_count_selected"] == 2
    assert payload["pages"] == [1, 2]
    assert payload["repeats"] == 2
    assert payload["warmup"] == 0
    assert payload["in_process"] is True
    assert payload["pages_per_second"] > 0
    assert payload["peak_memory_mb"] >= 0
    assert "in-process" in payload["memory_scope"]


def test_benchmark_warmup_is_discarded(
    tmp_path: Path,
    monkeypatch,
) -> None:
    bench = _load()

    class FakeEngine:
        engine_version = "fake-1"
        parse_calls = 0

        def __init__(self, **kwargs: object) -> None:
            pass

        def availability(self) -> str:
            return "INSTALLED"

        def parse_batch(
            self,
            pages: object,
            options: object,
            *,
            batch_size: int = 5,
            timeout: float = 120,
            memory_ceiling_mb: int | None = None,
        ) -> object:
            FakeEngine.parse_calls += 1
            page_list = list(pages)  # type: ignore[arg-type]
            return types.SimpleNamespace(pages=tuple(range(len(page_list))))

    monkeypatch.setattr(bench, "LiteParseOcrEngine", FakeEngine)
    pdf = _make_pdf(tmp_path / "sample.pdf", pages=1)
    output = tmp_path / "benchmark.json"

    result = bench.main(
        [
            "--pdf",
            str(pdf),
            "--output",
            str(output),
            "--repeats",
            "2",
            "--warmup",
            "2",
            "--in-process",
        ]
    )

    assert result == 0
    assert FakeEngine.parse_calls == 4
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["warmup"] == 2
    assert payload["repeats"] == 2
