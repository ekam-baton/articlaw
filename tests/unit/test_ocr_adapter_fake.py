"""T-011 adapter contract tests with a fake LiteParse (no real dependency)."""

from __future__ import annotations

import importlib
import json
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest

from core.ocr.models import (
    OcrEngine,
    OcrFailure,
    OcrLine,
    OcrOptions,
    OcrPageRef,
    OcrPageResult,
)
from core.ocr.registry import DEFAULT_REGISTRY
from core.pdf.models import BBox

WORKER = r"""
import sys

from core.ocr.adapters.liteparse_ocria import _worker_main

raise SystemExit(_worker_main())
"""


def _engine_factory():
    module = importlib.import_module("core.ocr.adapters.liteparse_ocria")
    return module.LiteParseOcrEngine(use_worker=False)


DEFAULT_REGISTRY.register("liteparse-ocria", _engine_factory)


def _engine() -> OcrEngine:
    return DEFAULT_REGISTRY.get("liteparse-ocria")


def _page(tmp_path: Path) -> OcrPageRef:
    pdf = tmp_path / "input.pdf"
    pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
    return OcrPageRef(
        input_path=pdf,
        input_sha256="0" * 64,
        page_number=1,
        page_count=1,
        page_width=612.0,
        page_height=792.0,
        page_units="pixels",
        page_origin="image",
    )


def _result(
    page_number: int = 1,
    page_count: int = 1,
    *,
    lines: int = 1,
    engine_version: str = "uninstalled",
) -> OcrPageResult:
    line_values = []
    for index in range(lines):
        line_values.append(
            OcrLine(
                text="OCRIA-OK" if lines == 1 else f"OCRIA-{index + 1}",
                bbox=BBox.from_dict(
                    {
                        "x0": 1.0,
                        "y0": 2.0,
                        "x1": 3.0,
                        "y1": 4.0,
                        "scale": 1000,
                        "units": "pixels",
                        "origin": "image",
                    }
                ),
                confidence=0.9,
                origin="OCR",
                engine_id="liteparse-ocria",
                engine_version=engine_version,
            )
        )
    return OcrPageResult(
        page_number=page_number,
        page_width=612.0,
        page_height=792.0,
        page_units="pixels",
        page_origin="image",
        lines=tuple(line_values),
        text="OCRIA-OK",
        engine_id="liteparse-ocria",
        engine_version=engine_version,
        warnings=(),
    )


def _page_number(tmp_path: Path, page_number: int, page_count: int = 3) -> OcrPageRef:
    pdf = tmp_path / "input.pdf"
    pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
    return OcrPageRef(
        input_path=pdf,
        input_sha256="0" * 64,
        page_number=page_number,
        page_count=page_count,
        page_width=612.0,
        page_height=792.0,
        page_units="pixels",
        page_origin="image",
    )


def _write_batch_fake(
    fake_dir: Path,
    pages_data: dict[int, dict[str, object]],
    *,
    sleep: float = 0.0,
) -> None:
    fake_dir.mkdir(parents=True, exist_ok=True)
    (fake_dir / "liteparse.py").write_text(
        """import json
import os
import time
import types
from pathlib import Path

PAGES = json.loads(Path(os.environ['FAKE_OCRIA_PAGES_JSON']).read_text())
SLEEP = float(os.environ.get('FAKE_OCRIA_SLEEP', '0'))
MODE = os.environ.get('FAKE_OCRIA_MODE', 'ok')

class Result:
    def __init__(self, payload):
        self.json = payload

class LiteParse:
    def __init__(self, **kwargs):
        self.kwargs = kwargs

    def parse(self, path):
        if SLEEP:
            time.sleep(SLEEP)
        if MODE == 'crash':
            raise RuntimeError('fake crash')
        if MODE == 'malformed':
            return Result([])
        target = int(self.kwargs.get('target_pages', '1'))
        payload = json.loads(json.dumps(PAGES[str(target)]))
        if MODE == 'backend':
            payload['backend'] = 'tesseract'
        if MODE == 'empty':
            payload['text'] = ''
            payload['lines'] = []
        return Result(payload)

models = types.SimpleNamespace(
    list=lambda: [] if MODE == 'model_missing' else ['ocria-nano']
)
""",
        encoding="utf-8",
    )


def _setup_batch_fake(
    tmp_path: Path,
    pages_data: dict[int, dict[str, object]],
    monkeypatch: pytest.MonkeyPatch,
    *,
    sleep: float = 0.0,
    mode: str = "ok",
) -> None:
    fake_dir = tmp_path / "fake"
    _write_batch_fake(fake_dir, pages_data, sleep=sleep)
    pages_file = tmp_path / "pages.json"
    pages_file.write_text(
        json.dumps({str(number): data for number, data in pages_data.items()}),
        encoding="utf-8",
    )
    monkeypatch.setenv("FAKE_OCRIA_PAGES_JSON", str(pages_file))
    monkeypatch.setenv("FAKE_OCRIA_SLEEP", str(sleep))
    monkeypatch.setenv("FAKE_OCRIA_MODE", mode)
    monkeypatch.setenv(
        "PYTHONPATH",
        str(fake_dir) + os.pathsep + str(Path(__file__).resolve().parents[2]),
    )


def _worker_engine() -> OcrEngine:
    module = importlib.import_module("core.ocr.adapters.liteparse_ocria")
    return module.LiteParseOcrEngine()


def _data(result: OcrPageResult, *, backend: str = "ocria-nano") -> dict[str, object]:
    value = result.to_dict()
    value["backend"] = backend
    return value


def _install_fake_liteparse(
    monkeypatch: pytest.MonkeyPatch,
    data: dict[str, object],
    *,
    models: tuple[str, ...] = ("ocria-nano",),
) -> None:
    fake = types.ModuleType("liteparse")

    class FakeResult:
        def __init__(self, payload: dict[str, object]) -> None:
            self.json = payload

    class FakeLiteParse:
        def __init__(self, **kwargs: object) -> None:
            self.kwargs = kwargs

        def parse(self, path: str) -> FakeResult:
            return FakeResult(data)

    fake.LiteParse = FakeLiteParse
    fake.models = types.SimpleNamespace(list=lambda: list(models))
    monkeypatch.setitem(sys.modules, "liteparse", fake)


def test_fake_liteparse_success_and_provenance(tmp_path: Path, monkeypatch) -> None:
    page = _page(tmp_path)
    result = _result()
    _install_fake_liteparse(monkeypatch, _data(result))

    engine = _engine()
    assert engine.availability() == "INSTALLED"
    output = engine.recognise(page, OcrOptions())
    assert output.text == "OCRIA-OK"
    assert output.engine_id == "liteparse-ocria"
    assert output.engine_version == "uninstalled"
    assert output.lines[0].bbox.units == "pixels"
    assert output.lines[0].bbox.origin == "image"


def test_backend_mismatch_raises_without_fallback(tmp_path: Path, monkeypatch) -> None:
    page = _page(tmp_path)
    _install_fake_liteparse(monkeypatch, _data(_result(), backend="tesseract"))

    engine = _engine()
    with pytest.raises(OcrFailure) as exc:
        engine.recognise(page, OcrOptions())
    assert exc.value.reason_code == "UNSUPPORTED"
    assert exc.value.install_hint is not None


def test_malformed_json_raises_typed_failure(tmp_path: Path, monkeypatch) -> None:
    page = _page(tmp_path)
    _install_fake_liteparse(monkeypatch, {})

    engine = _engine()
    with pytest.raises(OcrFailure) as exc:
        engine.recognise(page, OcrOptions())
    assert exc.value.reason_code == "MALFORMED"


def test_empty_result_raises_typed_failure(tmp_path: Path, monkeypatch) -> None:
    page = _page(tmp_path)
    result = _result()
    empty = result.to_dict()
    empty["text"] = ""
    empty["lines"] = []
    _install_fake_liteparse(monkeypatch, empty)

    engine = _engine()
    with pytest.raises(OcrFailure) as exc:
        engine.recognise(page, OcrOptions())
    assert exc.value.reason_code == "EMPTY"


def test_not_installed_and_model_missing(tmp_path: Path, monkeypatch) -> None:
    page = _page(tmp_path)
    monkeypatch.setitem(sys.modules, "liteparse", None)
    engine = _engine()
    assert engine.availability() == "NOT_INSTALLED"
    with pytest.raises(OcrFailure) as exc:
        engine.recognise(page, OcrOptions())
    assert exc.value.reason_code == "NOT_INSTALLED"

    monkeypatch.setitem(
        sys.modules,
        "liteparse",
        types.SimpleNamespace(models=types.SimpleNamespace(list=lambda: [])),
    )
    assert engine.availability() == "MODEL_MISSING"
    with pytest.raises(OcrFailure) as exc:
        engine.recognise(page, OcrOptions())
    assert exc.value.reason_code == "MODEL_MISSING"


def test_adapter_import_does_not_import_liteparse(tmp_path: Path) -> None:
    repo = Path(__file__).resolve().parents[2]
    code = (
        "import sys\n"
        "import core.ocr.adapters.liteparse_ocria\n"
        "assert 'liteparse' not in sys.modules\n"
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = str(repo) + os.pathsep + env.get("PYTHONPATH", "")
    subprocess.run(  # noqa: S603
        [sys.executable, "-c", code], cwd=repo, env=env, check=True
    )


def test_worker_contract_with_fake_liteparse(tmp_path: Path) -> None:
    page = _page(tmp_path)
    result = _result()
    fake_dir = tmp_path / "fake"
    fake_dir.mkdir()
    (fake_dir / "liteparse.py").write_text(
        "import json\n"
        "import os\n"
        "import types\n"
        "\n"
        "class Result:\n"
        "    def __init__(self, payload):\n"
        "        self.json = payload\n"
        "\n"
        "class LiteParse:\n"
        "    def __init__(self, **kwargs):\n"
        "        self.kwargs = kwargs\n"
        "\n"
        "    def parse(self, path):\n"
        "        return Result(json.loads(os.environ['FAKE_OCRIA_JSON']))\n"
        "\n"
        "models = types.SimpleNamespace(list=lambda: ['ocria-nano'])\n",
        encoding="utf-8",
    )
    request = {
        "input_path": str(page.input_path),
        "input_sha256": page.input_sha256,
        "page_number": page.page_number,
        "page_count": page.page_count,
        "page_width": page.page_width,
        "page_height": page.page_height,
        "page_units": page.page_units,
        "page_origin": page.page_origin,
        "dpi": 200,
        "languages": [],
        "password": None,
    }
    env = dict(os.environ)
    env["PYTHONPATH"] = str(fake_dir) + os.pathsep + str(Path(__file__).resolve().parents[2])
    env["FAKE_OCRIA_JSON"] = json.dumps(_data(result))
    script = tmp_path / "worker.py"
    script.write_text(WORKER, encoding="utf-8")
    proc = subprocess.run(  # noqa: S603
        [sys.executable, str(script)],
        input=json.dumps(request) + "\n",
        text=True,
        capture_output=True,
        env=env,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["result"]["text"] == "OCRIA-OK"
    assert payload["result"]["engine_id"] == "liteparse-ocria"


def test_parse_batch_worker_success(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pages = [_page_number(tmp_path, number, 3) for number in range(1, 4)]
    data = {number: _data(_result(page_number=number, page_count=3)) for number in range(1, 4)}
    _setup_batch_fake(tmp_path, data, monkeypatch)

    result = _worker_engine().parse_batch(pages, OcrOptions(), batch_size=2, timeout=10)

    assert [page.page_number for page in result.pages] == [1, 2, 3]
    assert result.batch_size == 2
    assert result.containment.startswith("subprocess timeout")


def test_parse_batch_worker_cap_exceeded(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pages = [_page_number(tmp_path, 1, 1)]
    data = {1: _data(_result(page_number=1, page_count=1, lines=2))}
    _setup_batch_fake(tmp_path, data, monkeypatch)
    module = importlib.import_module("core.ocr.adapters.liteparse_ocria")

    with pytest.raises(OcrFailure) as exc:
        module.LiteParseOcrEngine().parse_batch(
            pages,
            OcrOptions(),
            limits=module.BatchLimits(max_lines_per_page=1),
        )

    assert exc.value.reason_code == "CAP_EXCEEDED"


def test_parse_batch_worker_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pages = [_page_number(tmp_path, 1, 1)]
    data = {1: _data(_result(page_number=1, page_count=1))}
    _setup_batch_fake(tmp_path, data, monkeypatch, sleep=2)

    with pytest.raises(OcrFailure) as exc:
        _worker_engine().parse_batch(pages, OcrOptions(), timeout=0.5)

    assert exc.value.reason_code == "TIMEOUT"


@pytest.mark.parametrize(
    ("mode", "reason"),
    [
        ("crash", "CRASH"),
        ("malformed", "MALFORMED"),
        ("empty", "EMPTY"),
        ("backend", "UNSUPPORTED"),
    ],
)
def test_parse_batch_worker_failures(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    reason: str,
) -> None:
    pages = [_page_number(tmp_path, 1, 1)]
    data = {1: _data(_result(page_number=1, page_count=1))}
    _setup_batch_fake(tmp_path, data, monkeypatch, mode=mode)

    with pytest.raises(OcrFailure) as exc:
        _worker_engine().parse_batch(pages, OcrOptions(), timeout=10)

    assert exc.value.reason_code == reason


def test_parse_batch_worker_model_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pages = [_page_number(tmp_path, 1, 1)]
    data = {1: _data(_result(page_number=1, page_count=1))}
    _setup_batch_fake(tmp_path, data, monkeypatch, mode="model_missing")

    with pytest.raises(OcrFailure) as exc:
        _worker_engine().parse_batch(pages, OcrOptions(), timeout=10)

    assert exc.value.reason_code == "MODEL_MISSING"


def test_parse_batch_worker_not_installed_no_download(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pages = [_page_number(tmp_path, 1, 1)]
    fake_dir = tmp_path / "fake"
    fake_dir.mkdir()
    (fake_dir / "liteparse.py").write_text(
        "raise ImportError('blocked from tests')\n",
        encoding="utf-8",
    )
    monkeypatch.setenv(
        "PYTHONPATH",
        str(fake_dir) + os.pathsep + str(Path(__file__).resolve().parents[2]),
    )

    with pytest.raises(OcrFailure) as exc:
        _worker_engine().parse_batch(pages, OcrOptions(), timeout=10)

    assert exc.value.reason_code == "NOT_INSTALLED"


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="Windows memory ceiling requires an OS job object; not implemented",
)
def test_parse_batch_worker_memory_ceiling_reported(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pages = [_page_number(tmp_path, 1, 1)]
    data = {1: _data(_result(page_number=1, page_count=1))}
    _setup_batch_fake(tmp_path, data, monkeypatch)

    result = _worker_engine().parse_batch(
        pages,
        OcrOptions(),
        memory_ceiling_mb=512,
    )

    assert "POSIX RLIMIT_AS" in result.containment
    assert result.pages[0].page_number == 1


def test_parse_batch_windows_memory_ceiling_unsupported(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pages = [_page_number(tmp_path, 1, 1)]
    monkeypatch.setattr(sys, "platform", "win32")

    with pytest.raises(OcrFailure) as exc:
        _worker_engine().parse_batch(pages, OcrOptions(), memory_ceiling_mb=512)

    assert exc.value.reason_code == "UNSUPPORTED"
