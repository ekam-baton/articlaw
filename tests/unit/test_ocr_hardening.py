"""T-010 hardening: engine geometry, typed failures, resolved-page reuse,
DPI/confidence and null text handling."""

from __future__ import annotations

import hashlib
import json
import sys
import warnings
from dataclasses import replace
from pathlib import Path

import pytest

from core.job_store import InputRecord, JobReason, JobStore, PageCommit, PayloadCommit
from core.ocr.models import (
    NullOcrEngine,
    OcrEngine,
    OcrFailure,
    OcrOptions,
    OcrPageRef,
    OcrPageResult,
)
from core.ocr.pipeline import run_ocr
from core.ocr.runner import SubprocessOcrEngine
from core.pdf.models import BBox, PageExtraction, SourceRef, Word
from core.pdf.payload import dump_extraction, load_extraction
from core.state_machine import IllegalTransition, JobState
from tests.support import ingest_fixtures as fx
from tests.support.ocr_fixtures import ocr_page, t009_extraction

DOCUMENT_TEXT = "DOCUMENT-TEXT-ABC"
TEST_PASSWORD = "synthetic-test-only"  # noqa: S105 - documented synthetic fixture password


def _ocr_job(tmp_path: Path) -> tuple[JobStore, str, object]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    store, _audit, _config = fx.workspace(tmp_path)
    job_id = fx.new_job(store)
    data = fx.pdf(2)
    sha = hashlib.sha256(data).hexdigest()
    input_path = store.workspace / "jobs" / job_id / "input" / f"{sha}.pdf"
    input_path.parent.mkdir(parents=True, exist_ok=True)
    input_path.write_bytes(data)
    store._write(
        job_id,
        "ingest",
        JobState.INGESTED,
        None,
        "worker",
        InputRecord(sha, len(data), 2, "none"),
    )
    view = store.get_input(job_id)
    pages = (
        PageCommit(1, "OCR", "ocr_pending", 612.0, 792.0, 0),
        PageCommit(2, "NATIVE", "pdfminer_text_layer", 612.0, 792.0, 0),
    )
    result = t009_extraction(view.input_sha256, 2, ocr_pages={1})
    blob, payload_sha = dump_extraction(result)
    store.commit_extraction(
        job_id,
        key="native",
        actor="worker",
        pages=pages,
        payload=PayloadCommit(view.input_sha256, 2, payload_sha, blob),
    )
    return store, job_id, view


def test_repr_redacts_password() -> None:
    options = OcrOptions(dpi=300, languages=("eng",), password=TEST_PASSWORD)
    rendered = repr(options)
    assert TEST_PASSWORD not in rendered
    assert "<redacted>" in rendered
    assert "dpi=300" in rendered
    assert "languages=('eng',)" in rendered


def test_run_ocr_rejects_non_extracted_job_without_engine_call(tmp_path: Path) -> None:
    store, _audit, _config = fx.workspace(tmp_path)
    job_id = fx.new_job(store)
    data = fx.pdf(1)
    sha = hashlib.sha256(data).hexdigest()
    input_path = store.workspace / "jobs" / job_id / "input" / f"{sha}.pdf"
    input_path.parent.mkdir(parents=True, exist_ok=True)
    input_path.write_bytes(data)
    store._write(
        job_id,
        "ingest",
        JobState.INGESTED,
        None,
        "worker",
        InputRecord(sha, len(data), 1, "none"),
    )
    engine = _NoCallEngine()
    with pytest.raises(IllegalTransition):
        run_ocr(store, job_id, engine=engine, key="ocr")
    assert engine.calls == []


def _page_rows(store: JobStore, job_id: str) -> list[tuple[int, str, str]]:
    return [
        tuple(row)
        for row in store._conn.execute(  # noqa: S608
            "SELECT page, decision, reason_code FROM job_pages WHERE job_id = ? ORDER BY page",
            (job_id,),
        ).fetchall()
    ]


class _WrongGeometryEngine:
    engine_id = "fake"
    engine_version = "test"

    def __init__(
        self,
        *,
        page_number: int = 1,
        width: float = 612.0,
        height: float = 792.0,
    ) -> None:
        self.page_number = page_number
        self.width = width
        self.height = height

    def availability(self) -> str:
        return "INSTALLED"

    def recognise(self, page, options):
        return ocr_page(
            self.page_number,
            "WRONG-GEOMETRY",
            (72.0, 72.0, 200.0, 200.0),
            page_width=self.width,
            page_height=self.height,
            page_units="points",
            page_origin="pdf",
            bbox_units="points",
            bbox_origin="pdf",
        )


class _OutOfPageEngine:
    engine_id = "fake"
    engine_version = "test"

    def availability(self) -> str:
        return "INSTALLED"

    def recognise(self, page, options):
        return ocr_page(
            1,
            f"{DOCUMENT_TEXT} {TEST_PASSWORD}-OUT-OF-PAGE",
            (700000.0, 700000.0, 800000.0, 800000.0),
            page_units="points",
            page_origin="pdf",
            bbox_units="points",
            bbox_origin="pdf",
        )


class _RuntimeErrorEngine:
    engine_id = "fake"
    engine_version = "test"

    def availability(self) -> str:
        return "INSTALLED"

    def recognise(self, page, options):
        raise RuntimeError(f"engine exploded with {TEST_PASSWORD} and {DOCUMENT_TEXT}")


class _UnknownReasonEngine:
    engine_id = "fake"
    engine_version = "test"

    def availability(self) -> str:
        return "INSTALLED"

    def recognise(self, page, options):
        raise OcrFailure(
            "NOT_AN_ALLOWED_CODE",
            page_number=page.page_number,
            engine_id=self.engine_id,
            detail=f"{DOCUMENT_TEXT} {TEST_PASSWORD}",
        )


class _WrongEngineIdEngine:
    engine_id = "fake"
    engine_version = "test"

    def availability(self) -> str:
        return "INSTALLED"

    def recognise(self, page, options):
        return ocr_page(
            1,
            "WRONG-ENGINE-ID",
            (72.0, 72.0, 300.0, 200.0),
            engine_id="other",
            engine_version="test",
            page_units="points",
            page_origin="pdf",
            bbox_units="points",
            bbox_origin="pdf",
        )


class _AvailabilityRaisingEngine:
    engine_id = "boom"
    engine_version = "test"

    def availability(self) -> str:
        raise RuntimeError(f"availability failed with {TEST_PASSWORD} and {DOCUMENT_TEXT}")

    def recognise(self, page, options):
        raise AssertionError("availability failure must not call recognise")


class _NoCallEngine:
    engine_id = "no-call"
    engine_version = "test"

    def __init__(self) -> None:
        self.calls: list[int] = []

    def availability(self) -> str:
        return "INSTALLED"

    def recognise(self, page, options):
        self.calls.append(page.page_number)
        raise AssertionError("engine must not be called when no page is pending")


class _DpiConfidenceEngine:
    engine_id = "fake"
    engine_version = "test"

    def availability(self) -> str:
        return "INSTALLED"

    def recognise(self, page, options):
        return ocr_page(
            1,
            "DPI-CONFIDENCE",
            (72.0, 72.0, 300.0, 200.0),
            confidence=0.87,
            dpi=300,
            page_units="points",
            page_origin="pdf",
            bbox_units="points",
            bbox_origin="pdf",
        )


ENGINE_RECORD_SCRIPT = """
import json
import sys
from pathlib import Path

request = json.loads(sys.stdin.read())
Path(sys.argv[1]).write_text(
    json.dumps({"argv": sys.argv, "password": request.get("password")}),
    encoding="utf-8",
)
result = {
    "page_number": 1,
    "page_width": 612.0,
    "page_height": 792.0,
    "page_units": "points",
    "page_origin": "pdf",
    "lines": [
        {
            "text": "synthetic-page-text",
            "bbox": {
                "x0": 72000,
                "y0": 72000,
                "x1": 300000,
                "y1": 200000,
                "scale": 1000,
                "units": "points",
                "origin": "pdf",
            },
            "confidence": 0.9,
            "origin": "OCR",
            "engine_id": "fake",
            "engine_version": "test",
        }
    ],
    "text": "synthetic-page-text",
    "engine_id": "fake",
    "engine_version": "test",
}
sys.stdout.write(json.dumps({"result": result}))
"""


def test_password_is_not_passed_to_argv(tmp_path: Path) -> None:
    data = fx.pdf(1)
    input_path = tmp_path / "page.pdf"
    input_path.write_bytes(data)
    input_sha256 = hashlib.sha256(data).hexdigest()
    record_path = tmp_path / "engine_argv.json"
    script = tmp_path / "password_argv_engine.py"
    script.write_text(ENGINE_RECORD_SCRIPT, encoding="utf-8")
    engine = SubprocessOcrEngine(
        "fake",
        "test",
        [sys.executable, str(script), str(record_path)],
        timeout=5.0,
    )
    page = OcrPageRef(
        input_path=input_path,
        input_sha256=input_sha256,
        page_number=1,
        page_count=1,
        page_width=612.0,
        page_height=792.0,
        page_units="points",
        page_origin="pdf",
    )
    result = engine.recognise(page, OcrOptions(password=TEST_PASSWORD))
    assert "synthetic-page-text" in result.text
    recorded = json.loads(record_path.read_text(encoding="utf-8"))
    assert all(TEST_PASSWORD not in argument for argument in recorded["argv"])
    assert recorded["password"] == TEST_PASSWORD


BAD_UTF8_SCRIPT = """
import json
import sys

result = {
    "page_number": 1,
    "page_width": 612.0,
    "page_height": 792.0,
    "page_units": "points",
    "page_origin": "pdf",
    "lines": [
        {
            "text": "__DOCUMENT_TEXT__ __PASSWORD__-OUT-OF-PAGE",
            "bbox": {
                "x0": 72.0,
                "y0": 72.0,
                "x1": 300.0,
                "y1": 200.0,
                "scale": 1000,
                "units": "points",
                "origin": "pdf",
            },
            "confidence": 0.9,
            "origin": "OCR",
            "engine_id": "fake",
            "engine_version": "test",
        }
    ],
    "text": "__DOCUMENT_TEXT__ __PASSWORD__-OUT-OF-PAGE",
    "engine_id": "fake",
    "engine_version": "test",
    "dpi": 200,
}
sys.stdout.buffer.write(json.dumps({"result": result}).encode("utf-8"))
sys.stdout.buffer.write(b"\\xff\\xfe")
sys.exit(0)
"""


def _bad_utf8_engine(tmp_path: Path) -> SubprocessOcrEngine:
    script = tmp_path / "bad_utf8_engine.py"
    script.write_text(
        BAD_UTF8_SCRIPT.replace("__DOCUMENT_TEXT__", DOCUMENT_TEXT).replace(
            "__PASSWORD__", TEST_PASSWORD
        ),
        encoding="utf-8",
    )
    return SubprocessOcrEngine(
        "fake", "test", [__import__("sys").executable, str(script)], timeout=1.0
    )


FAILURE_SCRIPT = """
import json
import sys
import time

mode = sys.argv[1]
secret = "__DOCUMENT_TEXT__ __PASSWORD__"

if mode == "timeout":
    print(secret, file=sys.stdout)
    print(secret, file=sys.stderr)
    sys.stdout.flush()
    sys.stderr.flush()
    time.sleep(5)
elif mode == "crash":
    print(secret, file=sys.stdout)
    print(secret, file=sys.stderr)
    sys.exit(3)
elif mode == "malformed":
    sys.stdout.write('{"result": ' + secret)
    sys.exit(0)
else:
    line = {
        "text": secret,
        "bbox": {
            "x0": 72.0,
            "y0": 72.0,
            "x1": 300.0,
            "y1": 200.0,
            "scale": 1000,
            "units": "points",
            "origin": "pdf",
        },
        "confidence": 0.9,
        "origin": "OCR",
        "engine_id": "other" if mode == "identity" else "fake",
        "engine_version": "test",
    }
    result = {
        "page_number": 1,
        "page_width": 612.0,
        "page_height": 792.0,
        "page_units": "points",
        "page_origin": "pdf",
        "lines": [] if mode == "empty" else [line],
        "text": "" if mode == "empty" else secret,
        "engine_id": "other" if mode == "identity" else "fake",
        "engine_version": "test",
        "dpi": 200,
    }
    print(json.dumps({"result": result}))
    sys.exit(0)
"""


def _subprocess_failure_engine(
    tmp_path: Path, mode: str, *, timeout: float = 5.0
) -> SubprocessOcrEngine:
    script = tmp_path / f"failure_{mode}.py"
    script.write_text(
        FAILURE_SCRIPT.replace("__DOCUMENT_TEXT__", DOCUMENT_TEXT).replace(
            "__PASSWORD__", TEST_PASSWORD
        ),
        encoding="utf-8",
    )
    return SubprocessOcrEngine("fake", "test", [sys.executable, str(script), mode], timeout=timeout)


def _engine_for_failure_mode(tmp_path: Path, mode: str) -> OcrEngine:
    if mode == "bad_utf8":
        return _bad_utf8_engine(tmp_path)
    if mode == "missing_command":
        return SubprocessOcrEngine(
            "fake",
            "test",
            [str(tmp_path / "missing-engine.py")],
            timeout=1.0,
        )
    return _subprocess_failure_engine(
        tmp_path,
        mode,
        timeout=0.5 if mode == "timeout" else 5.0,
    )


def test_wrong_engine_page_number_or_size_fails_typed(tmp_path: Path) -> None:
    cases = [
        {"page_number": 2, "width": 612.0, "height": 792.0},
        {"page_number": 1, "width": 500.0, "height": 792.0},
        {"page_number": 1, "width": 612.0, "height": 700.0},
    ]
    for index, case in enumerate(cases):
        store, job_id, _view = _ocr_job(tmp_path / f"geometry-{index}")
        engine = _WrongGeometryEngine(**case)
        out = run_ocr(store, job_id, engine=engine, key=f"ocr-geometry-{index}")
        assert not out.success, case
        assert out.failure is not None
        assert out.failure.reason_code == "PAGE_MISMATCH", case
        assert out.job.state is JobState.FAILED, case
        assert _page_rows(store, job_id) == [
            (1, "UNUSABLE", "PAGE_MISMATCH"),
            (2, "NATIVE", "pdfminer_text_layer"),
        ], case


def test_unknown_engine_reason_is_allowlisted_to_engine_error(tmp_path: Path) -> None:
    store, job_id, _view = _ocr_job(tmp_path)
    out = run_ocr(store, job_id, engine=_UnknownReasonEngine(), key="ocr-unknown-reason")
    assert not out.success
    assert out.failure is not None
    assert out.failure.reason_code == "ENGINE_ERROR"
    assert out.job.state is JobState.FAILED
    rendered = f"{out.failure}".format() + (out.failure.detail or "")
    assert DOCUMENT_TEXT not in rendered
    assert TEST_PASSWORD not in rendered
    assert _page_rows(store, job_id) == [
        (1, "UNUSABLE", "ENGINE_ERROR"),
        (2, "NATIVE", "pdfminer_text_layer"),
    ]
    record = store.get_ocr_failure(job_id)
    assert record is not None
    assert record.reason_code == "ENGINE_ERROR"


def test_engine_identity_mismatch_is_rejected(tmp_path: Path) -> None:
    store, job_id, _view = _ocr_job(tmp_path)
    out = run_ocr(store, job_id, engine=_WrongEngineIdEngine(), key="ocr-wrong-engine-id")
    assert not out.success
    assert out.failure is not None
    assert out.failure.reason_code == "MALFORMED"
    assert out.job.state is JobState.FAILED
    assert _page_rows(store, job_id) == [
        (1, "UNUSABLE", "MALFORMED"),
        (2, "NATIVE", "pdfminer_text_layer"),
    ]


def test_availability_error_is_caught_and_typed(tmp_path: Path) -> None:
    store, job_id, _view = _ocr_job(tmp_path)
    out = run_ocr(store, job_id, engine=_AvailabilityRaisingEngine(), key="ocr-availability")
    assert not out.success
    assert out.failure is not None
    assert out.failure.reason_code == "ENGINE_ERROR"
    assert out.job.state is JobState.FAILED
    rendered = f"{out.failure}".format() + (out.failure.detail or "")
    assert DOCUMENT_TEXT not in rendered
    assert TEST_PASSWORD not in rendered
    record = store.get_ocr_failure(job_id)
    assert record is not None
    assert record.reason_code == "ENGINE_ERROR"
    assert TEST_PASSWORD not in repr(record)
    assert DOCUMENT_TEXT not in repr(record)
    assert _page_rows(store, job_id) == [
        (1, "UNUSABLE", "ENGINE_ERROR"),
        (2, "NATIVE", "pdfminer_text_layer"),
    ]


def test_out_of_page_box_fails_typed_and_commits_failure(tmp_path: Path) -> None:
    store, job_id, _view = _ocr_job(tmp_path)
    out = run_ocr(store, job_id, engine=_OutOfPageEngine(), key="ocr-out-of-page")
    assert not out.success
    assert out.failure is not None
    assert out.failure.reason_code == "OUT_OF_PAGE_BOX"
    assert out.job.state is JobState.FAILED
    rendered = f"{out.failure}".format() + (out.failure.detail or "")
    assert DOCUMENT_TEXT not in rendered
    assert TEST_PASSWORD not in rendered
    assert _page_rows(store, job_id) == [
        (1, "UNUSABLE", "OUT_OF_PAGE_BOX"),
        (2, "NATIVE", "pdfminer_text_layer"),
    ]


def test_non_utf8_engine_output_fails_typed(tmp_path: Path) -> None:
    store, job_id, _view = _ocr_job(tmp_path)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        out = run_ocr(store, job_id, engine=_bad_utf8_engine(tmp_path), key="ocr-bad-utf8")
    assert not any(
        issubclass(item.category, pytest.PytestUnhandledThreadExceptionWarning) for item in caught
    )
    assert not out.success
    assert out.failure is not None
    assert out.failure.reason_code == "MALFORMED"
    assert out.job.state is JobState.FAILED
    rendered = f"{out.failure}".format() + (out.failure.detail or "")
    assert DOCUMENT_TEXT not in rendered
    assert TEST_PASSWORD not in rendered
    assert _page_rows(store, job_id) == [
        (1, "UNUSABLE", "MALFORMED"),
        (2, "NATIVE", "pdfminer_text_layer"),
    ]


def test_missing_engine_command_fails_typed(tmp_path: Path) -> None:
    store, job_id, _view = _ocr_job(tmp_path)
    engine = SubprocessOcrEngine(
        "fake",
        "test",
        [str(tmp_path / "missing-engine.py")],
        timeout=1.0,
    )
    out = run_ocr(store, job_id, engine=engine, key="ocr-missing-command")
    assert not out.success
    assert out.failure is not None
    assert out.failure.reason_code == "ENGINE_MISSING"
    assert out.job.state is JobState.FAILED
    assert _page_rows(store, job_id) == [
        (1, "UNUSABLE", "ENGINE_MISSING"),
        (2, "NATIVE", "pdfminer_text_layer"),
    ]


@pytest.mark.parametrize(
    ("mode", "reason"),
    [
        ("timeout", "TIMEOUT"),
        ("crash", "CRASH"),
        ("malformed", "MALFORMED"),
        ("empty", "EMPTY"),
        ("identity", "MALFORMED"),
        ("bad_utf8", "MALFORMED"),
        ("missing_command", "ENGINE_MISSING"),
    ],
)
def test_runtime_failure_modes_are_typed_and_do_not_leak(
    tmp_path: Path, mode: str, reason: str
) -> None:
    store, job_id, _view = _ocr_job(tmp_path)
    out = run_ocr(
        store,
        job_id,
        engine=_engine_for_failure_mode(tmp_path, mode),
        key=f"ocr-mode-{mode}",
    )
    assert not out.success
    assert out.failure is not None
    assert out.failure.reason_code == reason
    assert out.job.state is JobState.FAILED
    rendered = f"{out.failure}".format() + (out.failure.detail or "") + repr(out.failure)
    assert DOCUMENT_TEXT not in rendered
    assert TEST_PASSWORD not in rendered
    record = store.get_ocr_failure(job_id)
    assert record is not None
    assert record.reason_code == reason
    expected_hints = {
        "timeout": "The OCR engine exceeded its time limit.",
        "crash": "The OCR engine exited without a valid result.",
        "missing_command": (
            "The OCR engine command could not be found. Install the engine and retry."
        ),
    }
    assert record.install_hint == expected_hints.get(mode)
    assert DOCUMENT_TEXT not in repr(record)
    assert TEST_PASSWORD not in repr(record)


def test_engine_runtime_error_is_typed_without_leaking_document_text_or_password(
    tmp_path: Path,
) -> None:
    store, job_id, _view = _ocr_job(tmp_path)
    out = run_ocr(store, job_id, engine=_RuntimeErrorEngine(), key="ocr-runtime")
    assert not out.success
    assert out.failure is not None
    assert out.failure.reason_code == "ENGINE_ERROR"
    assert out.job.state is JobState.FAILED
    rendered = f"{out.failure}".format() + (out.failure.detail or "")
    assert DOCUMENT_TEXT not in rendered
    assert TEST_PASSWORD not in rendered
    assert _page_rows(store, job_id) == [
        (1, "UNUSABLE", "ENGINE_ERROR"),
        (2, "NATIVE", "pdfminer_text_layer"),
    ]


def _first_ocr(store: JobStore, job_id: str, key: str) -> None:
    out = run_ocr(
        store,
        job_id,
        engine=FakeOcrEngineForTest(),
        key=key,
    )
    assert out.success, out.failure


class FakeOcrEngineForTest:
    engine_id = "fake"
    engine_version = "test"

    def availability(self) -> str:
        return "INSTALLED"

    def recognise(self, page, options):
        return ocr_page(
            page.page_number,
            "OCR-ONLY",
            (72.0, 72.0, 300.0, 200.0),
            page_units="points",
            page_origin="pdf",
            bbox_units="points",
            bbox_origin="pdf",
        )


def test_new_key_with_no_engine_does_not_requeue_ocr_ok_pages(tmp_path: Path) -> None:
    store, job_id, _view = _ocr_job(tmp_path)
    _first_ocr(store, job_id, "ocr-first")
    before = store.get_extraction(job_id).payload_sha256
    before_transitions = len(store.transitions(job_id))

    out = run_ocr(store, job_id, engine=NullOcrEngine(), key="ocr-second")

    assert out.success, out.failure
    assert out.committed is False
    assert len(store.transitions(job_id)) == before_transitions
    assert store.get_extraction(job_id).payload_sha256 == before
    result = load_extraction(
        store.get_extraction(job_id).payload,
        expected_sha256=store.get_extraction(job_id).payload_sha256,
    )
    assert result.pages[0].text == "OCR-ONLY"
    assert result.pages[0].reason_code == "ocr_ok"


def test_new_key_with_resolved_pages_does_not_call_engine(tmp_path: Path) -> None:
    store, job_id, _view = _ocr_job(tmp_path)
    _first_ocr(store, job_id, "ocr-first")
    before = store.get_extraction(job_id).payload_sha256
    before_transitions = len(store.transitions(job_id))
    engine = _NoCallEngine()

    out = run_ocr(store, job_id, engine=engine, key="ocr-second")

    assert out.success, out.failure
    assert engine.calls == []
    assert out.committed is False
    assert len(store.transitions(job_id)) == before_transitions
    assert store.get_extraction(job_id).payload_sha256 == before


def test_pdf_point_page_units_are_labelled_points_pdf(tmp_path: Path) -> None:
    store, job_id, _view = _ocr_job(tmp_path)
    engine = _PointsEngine()
    out = run_ocr(store, job_id, engine=engine, key="ocr-points")
    assert out.success, out.failure
    assert len(engine.refs) == 1
    assert engine.refs[0].page_units == "points"
    assert engine.refs[0].page_origin == "pdf"
    result = load_extraction(
        store.get_extraction(job_id).payload,
        expected_sha256=store.get_extraction(job_id).payload_sha256,
    )
    page = result.pages[0]
    assert page.page_units == "points"
    assert page.words[0].bbox.units == "points"
    assert page.words[0].bbox.origin == "pdf"


class _PointsEngine:
    engine_id = "fake"
    engine_version = "test"

    def __init__(self) -> None:
        self.refs: list[object] = []

    def availability(self) -> str:
        return "INSTALLED"

    def recognise(self, page, options):
        self.refs.append(page)
        return ocr_page(
            page.page_number,
            "POINTS",
            (72.0, 72.0, 300.0, 200.0),
            page_units="points",
            page_origin="pdf",
            bbox_units="points",
            bbox_origin="pdf",
        )


def test_ocr_payload_retains_dpi_and_confidence(tmp_path: Path) -> None:
    store, job_id, _view = _ocr_job(tmp_path)
    out = run_ocr(store, job_id, engine=_DpiConfidenceEngine(), key="ocr-dpi-confidence")
    assert out.success, out.failure
    extraction = store.get_extraction(job_id)
    result = load_extraction(extraction.payload, expected_sha256=extraction.payload_sha256)
    page = result.pages[0]
    assert page.dpi == 300
    assert page.words[0].confidence == 0.87
    data = json.loads(extraction.payload)
    assert data["pages"][0]["dpi"] == 300
    assert data["pages"][0]["words"][0]["confidence"] == 0.87


def test_from_dict_rejects_null_line_text() -> None:
    data = ocr_page(1, "OK", (72.0, 72.0, 300.0, 200.0)).to_dict()
    data["lines"][0]["text"] = None
    with pytest.raises(ValueError):
        OcrPageResult.from_dict(data)


def test_from_dict_rejects_null_page_text() -> None:
    data = ocr_page(1, "OK", (72.0, 72.0, 300.0, 200.0)).to_dict()
    data["text"] = None
    with pytest.raises(ValueError):
        OcrPageResult.from_dict(data)


def test_from_dict_rejects_null_pdf_page_text() -> None:
    page = PageExtraction(
        page_number=1,
        page_width=612.0,
        page_height=792.0,
        rotation=0,
        words=(),
        text=None,  # type: ignore[arg-type]
        decision="NATIVE",
        reason_code="pdfminer_text_layer",
        engine="pdfminer",
        engine_version="test",
    )
    with pytest.raises(ValueError):
        PageExtraction.from_dict(page.to_dict())


def test_from_dict_rejects_non_string_pdf_page_text() -> None:
    page = PageExtraction(
        page_number=1,
        page_width=612.0,
        page_height=792.0,
        rotation=0,
        words=(),
        text="OK",
        decision="NATIVE",
        reason_code="pdfminer_text_layer",
        engine="pdfminer",
        engine_version="test",
    )
    data = page.to_dict()
    data["text"] = ["not", "text"]
    with pytest.raises(ValueError):
        PageExtraction.from_dict(data)


def test_from_dict_rejects_null_word_text() -> None:
    word = Word(
        text="OK",
        bbox=BBox(0, 0, 100, 100),
        source=SourceRef("0" * 64, 1, "NATIVE", "pdfminer", "1"),
    )
    page = PageExtraction(
        page_number=1,
        page_width=612.0,
        page_height=792.0,
        rotation=0,
        words=(word,),
        text="OK",
        decision="NATIVE",
        reason_code="pdfminer_text_layer",
        engine="pdfminer",
        engine_version="test",
    )
    data = page.to_dict()
    data["words"][0]["text"] = None
    with pytest.raises(ValueError):
        PageExtraction.from_dict(data)


def test_legacy_payload_encoding_omits_optional_fields() -> None:
    ocr = ocr_page(
        1,
        "OK",
        (72.0, 72.0, 300.0, 200.0),
        page_units="points",
        page_origin="pdf",
        bbox_units="points",
        bbox_origin="pdf",
    )
    assert "dpi" not in ocr.to_dict()

    word = Word(
        text="OK",
        bbox=BBox(0, 0, 100, 100),
        source=SourceRef("0" * 64, 1, "NATIVE", "pdfminer", "1"),
    )
    assert "confidence" not in word.to_dict()

    page = PageExtraction(
        page_number=1,
        page_width=612.0,
        page_height=792.0,
        rotation=0,
        words=(),
        text="OK",
        decision="NATIVE",
        reason_code="pdfminer_text_layer",
        engine="pdfminer",
        engine_version="test",
    )
    assert "dpi" not in page.to_dict()
    assert replace(page, dpi=300).to_dict()["dpi"] == 300


def test_run_ocr_failure_persists_install_hint_and_availability(tmp_path: Path) -> None:
    store, job_id, _view = _ocr_job(tmp_path)
    engine = NullOcrEngine()
    out = run_ocr(store, job_id, engine=engine, key="ocr-fail")
    assert not out.success
    record = store.get_ocr_failure(job_id)
    assert record is not None
    assert record.reason_code == "NOT_INSTALLED"
    assert record.availability == "NOT_INSTALLED"
    assert record.engine_id == "null"
    assert record.page_number == 1
    assert record.install_hint == out.failure.install_hint
    assert record.payload_sha256


def test_run_ocr_failure_record_omits_detail_and_document_text(tmp_path: Path) -> None:
    store, job_id, _view = _ocr_job(tmp_path)
    engine = _LeakyEngine()
    out = run_ocr(store, job_id, engine=engine, key="ocr-leaky")
    assert not out.success
    record = store.get_ocr_failure(job_id)
    assert record is not None
    assert record.reason_code == "ENGINE_ERROR"
    assert record.availability == "INSTALLED"
    assert record.install_hint is None
    assert not hasattr(record, "detail")
    assert DOCUMENT_TEXT not in repr(record)
    assert TEST_PASSWORD not in repr(record)
    rendered = f"{out.failure}".format() + (out.failure.detail or "") + repr(out.failure)
    assert DOCUMENT_TEXT not in rendered
    assert TEST_PASSWORD not in rendered


class _LeakyEngine:
    engine_id = "fake"
    engine_version = "test"

    def availability(self) -> str:
        return "INSTALLED"

    def recognise(self, page, options):
        raise OcrFailure(
            "ENGINE_ERROR",
            page_number=page.page_number,
            engine_id=self.engine_id,
            detail=f"{DOCUMENT_TEXT} {TEST_PASSWORD}",
        )


def test_ocr_failure_commit_crash_leaves_no_partial_failure_record(
    tmp_path: Path, monkeypatch
) -> None:
    store, job_id, _view = _ocr_job(tmp_path)
    old = store.get_extraction(job_id).payload_sha256
    original_fault = store._fault

    def fault(point: str) -> None:
        if point == "before_commit":
            raise RuntimeError("injected crash before commit")
        original_fault(point)

    monkeypatch.setattr(store, "_fault", fault)
    with pytest.raises(RuntimeError, match="injected crash"):
        run_ocr(store, job_id, engine=NullOcrEngine(), key="ocr-crash")
    assert store.get_ocr_failure(job_id) is None
    assert store.get_job(job_id).state is JobState.EXTRACTED
    assert store.get_extraction(job_id).payload_sha256 == old


def test_failed_ocr_commit_replay_does_not_duplicate_the_record(tmp_path: Path) -> None:
    store, job_id, _view = _ocr_job(tmp_path)
    before = store.get_extraction(job_id)
    pages = tuple(
        replace(page, decision="UNUSABLE", reason_code="NOT_INSTALLED") if page.page == 1 else page
        for page in before.pages
    )
    out = run_ocr(store, job_id, engine=NullOcrEngine(), key="ocr-fail")
    assert not out.success
    record = store.get_ocr_failure(job_id)
    assert record is not None
    store.commit_ocr_result(
        job_id,
        key="ocr-fail",
        actor="worker",
        pages=pages,
        reason=JobReason.STAGE_ERROR,
        ocr_failure=record,
    )
    assert store.get_ocr_failure(job_id) == record
    assert (
        store._conn.execute(
            "SELECT COUNT(*) FROM job_ocr_failures WHERE job_id = ?", (job_id,)
        ).fetchone()[0]
        == 1
    )
