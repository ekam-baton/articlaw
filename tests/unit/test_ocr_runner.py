"""T-010 subprocess runner: success, typed failures, identity, timeouts, output limits."""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import pytest

from core.ocr.models import OcrFailure, OcrOptions, OcrPageRef
from core.ocr.runner import SubprocessOcrEngine

SCRIPT = r"""
import json
import os
import sys
import time

request = json.load(sys.stdin)
mode = os.environ.get("MODE", "ok")
if mode == "timeout":
    time.sleep(10)
if mode == "crash":
    sys.exit(7)
if mode == "malformed":
    sys.stdout.write("not json\n")
    sys.exit(0)
if mode == "empty":
    result = {
        "page_number": request["page_number"],
        "page_width": request["page_width"],
        "page_height": request["page_height"],
        "page_units": request["page_units"],
        "page_origin": request["page_origin"],
        "lines": [],
        "text": "",
        "engine_id": "fake",
        "engine_version": "test",
    }
    print(json.dumps({"result": result}))
    sys.exit(0)
if mode == "wrong-id":
    pass
if mode == "heartbeat":
    heartbeat = os.environ["HEARTBEAT"]
    while True:
        with open(heartbeat, "w", encoding="utf-8") as handle:
            handle.write(str(time.time()))
        time.sleep(0.05)
if mode == "output":
    sys.stdout.write("x" * 100000)
    sys.exit(0)
result_engine_id = "other" if mode == "wrong-id" else "fake"
result = {
    "page_number": request["page_number"],
    "page_width": request["page_width"],
    "page_height": request["page_height"],
    "page_units": request["page_units"],
    "page_origin": request["page_origin"],
    "lines": [
        {
            "text": "SUBPROCESS-OK",
            "bbox": {
                "x0": 1.0,
                "y0": 2.0,
                "x1": 3.0,
                "y1": 4.0,
                "scale": 1000,
                "units": request["page_units"],
                "origin": request["page_origin"],
            },
            "confidence": 0.9,
            "origin": "OCR",
            "engine_id": result_engine_id,
            "engine_version": "test",
        }
    ],
    "text": "SUBPROCESS-OK",
    "engine_id": result_engine_id,
    "engine_version": "test",
    "warnings": [],
}
print(json.dumps({"result": result}))
"""


def _script(tmp_path: Path) -> Path:
    path = tmp_path / "fake_engine.py"
    path.write_text(SCRIPT, encoding="utf-8")
    return path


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


def test_subprocess_success(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("MODE", "ok")
    engine = SubprocessOcrEngine(
        "fake", "test", [sys.executable, str(_script(tmp_path))], timeout=1.0
    )
    result = engine.recognise(_page(tmp_path), OcrOptions())
    assert result.text == "SUBPROCESS-OK"
    assert result.engine_id == "fake"
    assert result.engine_version == "test"
    assert result.lines[0].bbox.units == "pixels"
    assert result.lines[0].bbox.origin == "image"


@pytest.mark.parametrize(
    ("mode", "reason"),
    [
        ("timeout", "TIMEOUT"),
        ("crash", "CRASH"),
        ("malformed", "MALFORMED"),
        ("empty", "EMPTY"),
    ],
)
def test_subprocess_typed_failures(tmp_path: Path, monkeypatch, mode: str, reason: str) -> None:
    monkeypatch.setenv("MODE", mode)
    engine = SubprocessOcrEngine(
        "fake", "test", [sys.executable, str(_script(tmp_path))], timeout=0.5
    )
    with pytest.raises(OcrFailure) as exc:
        engine.recognise(_page(tmp_path), OcrOptions())
    assert exc.value.reason_code == reason
    assert exc.value.page_number == 1


def test_password_is_only_on_stdin_not_argv_env_or_files(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("MODE", "ok")
    monkeypatch.setenv("OCR_SECRET", "not-the-password")
    engine = SubprocessOcrEngine(
        "fake", "test", [sys.executable, str(_script(tmp_path))], timeout=1.0
    )
    password = "".join(["TOP", "-SECRET", "-PASSWORD"])
    result = engine.recognise(_page(tmp_path), OcrOptions(password=password))

    assert result.text == "SUBPROCESS-OK"
    assert "TOP-SECRET-PASSWORD" not in " ".join(engine._command)
    assert "TOP-SECRET-PASSWORD" not in os.environ
    assert not (tmp_path / "TOP-SECRET-PASSWORD").exists()


def test_engine_identity_mismatch_is_typed(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("MODE", "wrong-id")
    engine = SubprocessOcrEngine(
        "fake", "test", [sys.executable, str(_script(tmp_path))], timeout=1.0
    )
    with pytest.raises(OcrFailure) as exc:
        engine.recognise(_page(tmp_path), OcrOptions())
    assert exc.value.reason_code == "MALFORMED"
    assert "engine identity" in (exc.value.detail or "")


def test_timeout_kills_child_and_stops_heartbeat(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("MODE", "heartbeat")
    heartbeat = tmp_path / "heartbeat"
    monkeypatch.setenv("HEARTBEAT", str(heartbeat))
    engine = SubprocessOcrEngine(
        "fake", "test", [sys.executable, str(_script(tmp_path))], timeout=0.3
    )
    with pytest.raises(OcrFailure) as exc:
        engine.recognise(_page(tmp_path), OcrOptions())
    assert exc.value.reason_code == "TIMEOUT"
    assert heartbeat.exists()
    first = heartbeat.read_text()
    time.sleep(0.75)
    second = heartbeat.read_text()
    assert first == second


def test_output_limit_is_typed(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("MODE", "output")
    monkeypatch.setattr("core.ocr.runner._MAX_OUTPUT_BYTES", 1024)
    engine = SubprocessOcrEngine(
        "fake", "test", [sys.executable, str(_script(tmp_path))], timeout=1.0
    )
    with pytest.raises(OcrFailure) as exc:
        engine.recognise(_page(tmp_path), OcrOptions())
    assert exc.value.reason_code == "OUTPUT_LIMIT"
