"""The OCR failure record must survive recovery and must be proven against the audit log."""

from __future__ import annotations

from pathlib import Path

import pytest

from core.job_store import JobState, JobStoreCorruptError
from core.ocr.models import FakeOcrEngine, NullOcrEngine, OcrFailure, OcrOptions, OcrPageRef
from core.ocr.pipeline import run_ocr
from tests.unit.test_ocr_job_store import _ocr_job


def test_reconcile_accepts_an_untouched_store_after_an_ocr_failure(tmp_path: Path) -> None:
    store, job_id, _view = _ocr_job(tmp_path)
    run_ocr(store, job_id, engine=NullOcrEngine(), key="fail")

    store.reconcile()

    assert store.get_job(job_id).state is JobState.FAILED
    assert store.get_ocr_failure(job_id) is not None


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE job_ocr_failures SET reason_code = 'EDITED'",
        "UPDATE job_ocr_failures SET install_hint = 'edited by hand'",
        "DELETE FROM job_ocr_failures",
    ],
)
def test_edited_or_removed_failure_record_is_refused(tmp_path: Path, statement: str) -> None:
    store, job_id, _view = _ocr_job(tmp_path)
    run_ocr(store, job_id, engine=NullOcrEngine(), key="fail")
    store._conn.execute(statement)
    store._conn.commit()

    with pytest.raises(JobStoreCorruptError):
        store.get_ocr_failure(job_id)


class _Raises(FakeOcrEngine):
    def __init__(self, **kwargs: object) -> None:
        super().__init__({})
        self.kwargs = kwargs

    def recognise(self, page: OcrPageRef, options: OcrOptions) -> object:
        raise OcrFailure("CRASH", **self.kwargs)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "claimed",
    [
        {"page_number": 5000},
        {"page_number": 2},
        {"engine_id": "E" * 200},
        {"engine_id": "SYNTHETIC CLIENT TEXT"},
    ],
)
def test_failure_identity_comes_from_the_request_not_the_engine(
    tmp_path: Path, claimed: dict[str, object]
) -> None:
    store, job_id, _view = _ocr_job(tmp_path)
    engine = _Raises(**claimed)

    outcome = run_ocr(store, job_id, engine=engine, key="fail")

    assert not outcome.success
    record = store.get_ocr_failure(job_id)
    assert record is not None
    assert (record.page_number, record.engine_id) == (1, engine.engine_id)
    assert store.get_job(job_id).state is JobState.FAILED
