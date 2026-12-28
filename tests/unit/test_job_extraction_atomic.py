"""T-009 atomic extraction commit and supervisor tests.

The commit tests use synthetic PDFs and in-memory results only. They cover the audit-first
single-transaction contract, crash recovery at each commit point, idempotent replay, and the
supervisor's typed failure/resume paths. No client data or real document text is used.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Literal

import pytest

from core.audit import AuditLog
from core.ingest.service import ingest_pdf
from core.job_store import (
    ExtractionNotFound,
    IdempotencyConflict,
    InputView,
    InvalidJobRequest,
    JobReason,
    JobStore,
    JobStoreCorruptError,
    JobView,
    PageCommit,
    PayloadCommit,
    ReconcileResult,
)
from core.pdf import supervisor as supervisor_module
from core.pdf import worker as worker_module
from core.pdf.limits import ExtractionLimits
from core.pdf.models import ExtractionResult, PageExtraction
from core.pdf.payload import canonical_json_bytes, dump_extraction, load_extraction
from core.pdf.supervisor import (
    PdfExtractionSupervisor,
    ScratchReconciliationResult,
    reconcile_job_scratch,
)
from core.state_machine import JobState
from tests.support import ingest_fixtures as fx
from tests.support.job_fixtures import SimulatedCrash, crash_at

S = JobState
AUDIT_HASH_KEYS = {"idem", "request", "lastc", "intent", "rsn", "inp", "pages", "payload"}


def _setup(
    root: Path,
    *,
    data: bytes | None = None,
    fault_hook: Callable[[str], None] | None = None,
) -> tuple[JobStore, AuditLog, str, InputView]:
    store, audit, config = fx.workspace(root, fault_hook=fault_hook)
    job_id = fx.new_job(store)
    view = ingest_pdf(store, job_id, io.BytesIO(data or fx.pdf(2)), config=config)
    return store, audit, job_id, view


def _input_path(root: Path, job_id: str, view: InputView) -> Path:
    return root / "jobs" / job_id / "input" / f"{view.input_sha256}.pdf"


def _pages(
    page_count: int = 2,
    decision: Literal["NATIVE", "OCR", "UNUSABLE"] = "NATIVE",
    reason: str = "pdfminer_text_layer",
) -> tuple[PageCommit, ...]:
    return tuple(
        PageCommit(page, decision, reason, 612.0, 792.0, 0) for page in range(1, page_count + 1)
    )


def _unusable(page_count: int, reason: str) -> tuple[PageCommit, ...]:
    return tuple(
        PageCommit(page, "UNUSABLE", reason, 1.0, 1.0, 0) for page in range(1, page_count + 1)
    )


def _result(
    view: InputView,
    *,
    page_count: int = 2,
    decision: Literal["NATIVE", "OCR", "UNUSABLE"] = "NATIVE",
    reason: str = "pdfminer_text_layer",
    extractor: str = "pdfminer.six",
    version: str = "20260107",
    text: str = "",
) -> ExtractionResult:
    sha = view.input_sha256
    return ExtractionResult(
        sha,
        page_count,
        extractor,
        version,
        tuple(
            PageExtraction(
                page,
                612.0,
                792.0,
                0,
                (),
                text,
                decision,
                reason,
                extractor,
                version,
            )
            for page in range(1, page_count + 1)
        ),
    )


def _payload(view: InputView, result: ExtractionResult) -> PayloadCommit:
    sha = view.input_sha256
    blob, payload_sha256 = dump_extraction(result)
    return PayloadCommit(sha, result.page_count, payload_sha256, blob)


def _commit(
    store: JobStore,
    job_id: str,
    view: InputView,
    *,
    key: str = "extract-1",
    extractor: str = "pdfminer.six",
    version: str = "20260107",
    text: str = "",
) -> tuple[JobView, tuple[PageCommit, ...], ExtractionResult, PayloadCommit]:
    pages = _pages()
    result = _result(view, extractor=extractor, version=version, text=text)
    payload = _payload(view, result)
    out = store.commit_extraction(
        job_id,
        key=key,
        actor="worker",
        pages=pages,
        payload=payload,
    )
    return out, pages, result, payload


def _rows(store: JobStore, table: str) -> int:
    queries = {
        "job_pages": "SELECT count(*) FROM job_pages",
        "job_payloads": "SELECT count(*) FROM job_payloads",
        "pending_ops": "SELECT count(*) FROM pending_ops",
    }
    return int(store._conn.execute(queries[table]).fetchone()[0])


def _require_pdfminer() -> None:
    pytest.importorskip("pdfminer")


def _armed_crash_hook(state: dict[str, bool], point: str) -> Callable[[str], None]:
    def hook(current: str) -> None:
        if state["armed"] and current == point:
            crash_at(point)(point)

    return hook


def test_commit_extraction_persists_pages_payload_and_transition(tmp_path: Path) -> None:
    store, audit, job_id, view = _setup(tmp_path)
    out, pages, result, payload = _commit(store, job_id, view)

    assert out.state is S.EXTRACTED
    assert len(store.transitions(job_id)) == 3
    assert all(t.confirmed for t in store.transitions(job_id))
    view_out = store.get_extraction(job_id)
    assert view_out.input_sha256 == view.input_sha256
    assert view_out.payload_sha256 == payload.payload_sha256
    loaded = load_extraction(view_out.payload, expected_sha256=view_out.payload_sha256)
    assert [p.page_number for p in loaded.pages] == [1, 2]
    assert all(p.decision == "NATIVE" for p in loaded.pages)
    assert all(p.page_width == 612.0 and p.page_height == 792.0 for p in loaded.pages)
    assert _rows(store, "job_pages") == 2
    assert _rows(store, "job_payloads") == 1
    assert store.reconcile() == ReconcileResult(aborted=0, confirmed=0, pending_removed=0)

    events = [e for e in audit.iter_entries().entries if e.action == "job.transition.extracted"]
    assert len(events) == 1
    hashes = events[0].object_hashes
    assert set(hashes) <= AUDIT_HASH_KEYS
    assert len(hashes) <= 16
    assert all(len(value) == 64 for value in hashes.values())


def test_failed_extraction_commits_no_payload_and_reconciles_clean(tmp_path: Path) -> None:
    store, audit, job_id, view = _setup(tmp_path)
    out = store.commit_extraction(
        job_id,
        key="extract-fail",
        actor="worker",
        pages=_unusable(2, "worker_crashed"),
        reason=JobReason.WORKER_INTERRUPTED,
    )

    assert out.state is S.FAILED
    assert store.get_job(job_id).state is S.FAILED
    assert _rows(store, "job_pages") == 2
    assert _rows(store, "job_payloads") == 0
    assert store._conn.execute(
        "SELECT decision, reason_code FROM job_pages ORDER BY page"
    ).fetchall() == [("UNUSABLE", "worker_crashed"), ("UNUSABLE", "worker_crashed")]
    with pytest.raises(ExtractionNotFound):
        store.get_extraction(job_id)
    assert store.reconcile() == ReconcileResult(aborted=0, confirmed=0, pending_removed=0)

    events = [e for e in audit.iter_entries().entries if e.action == "job.transition.failed"]
    assert len(events) == 1
    assert set(events[0].object_hashes) <= AUDIT_HASH_KEYS
    assert all(len(value) == 64 for value in events[0].object_hashes.values())


def test_same_key_with_different_payload_is_rejected(tmp_path: Path) -> None:
    store, audit, job_id, view = _setup(tmp_path)
    _, _, _, payload_a = _commit(store, job_id, view, key="extract-1")
    result_b = _result(view, extractor="other-extractor", version="2")
    payload_b = _payload(view, result_b)

    with pytest.raises(IdempotencyConflict):
        store.commit_extraction(
            job_id,
            key="extract-1",
            actor="worker",
            pages=_pages(),
            payload=payload_b,
        )

    assert store.get_job(job_id).state is S.EXTRACTED
    assert len(store.transitions(job_id)) == 3
    assert store.get_extraction(job_id).payload_sha256 == payload_a.payload_sha256


def test_page_count_mismatch_leaves_no_partial_rows(tmp_path: Path) -> None:
    store, audit, job_id, view = _setup(tmp_path)
    pages = _pages(1)
    result = _result(view, page_count=1)
    payload = _payload(view, result)

    with pytest.raises(InvalidJobRequest):
        store.commit_extraction(
            job_id,
            key="extract-bad",
            actor="worker",
            pages=pages,
            payload=payload,
        )

    assert store.get_job(job_id).state is S.INGESTED
    assert _rows(store, "job_pages") == 0
    assert _rows(store, "job_payloads") == 0
    assert store.reconcile() == ReconcileResult(aborted=0, confirmed=0, pending_removed=0)


def test_failure_commit_rejects_unsupported_reason(tmp_path: Path) -> None:
    store, audit, job_id, view = _setup(tmp_path)
    with pytest.raises(InvalidJobRequest):
        store.commit_extraction(
            job_id,
            key="extract-bad-reason",
            actor="worker",
            pages=_unusable(2, "worker_crashed"),
            reason=JobReason.CANCELLED_BY_OWNER,
        )
    assert store.get_job(job_id).state is S.INGESTED
    assert _rows(store, "job_pages") == 0
    assert _rows(store, "job_payloads") == 0


def test_before_commit_crash_leaves_no_partial_rows_and_reruns(tmp_path: Path) -> None:
    state = {"armed": False}
    store, audit, job_id, view = _setup(
        tmp_path, fault_hook=_armed_crash_hook(state, "before_commit")
    )
    payload = _payload(view, _result(view))
    state["armed"] = True
    with pytest.raises(SimulatedCrash):
        store.commit_extraction(
            job_id,
            key="extract-1",
            actor="worker",
            pages=_pages(),
            payload=payload,
        )
    state["armed"] = False
    store.close()

    store2, _, _ = fx.workspace(tmp_path)
    assert store2.get_job(job_id).state is S.INGESTED
    assert _rows(store2, "job_pages") == 0
    assert _rows(store2, "job_payloads") == 0
    assert store2.reconcile().aborted in (0, 1)
    assert _rows(store2, "pending_ops") == 0

    out = store2.commit_extraction(
        job_id,
        key="extract-1",
        actor="worker",
        pages=_pages(),
        payload=payload,
    )
    assert out.state is S.EXTRACTED
    assert len(store2.transitions(job_id)) == 3
    assert all(t.confirmed for t in store2.transitions(job_id))
    assert store2.reconcile() == ReconcileResult(aborted=0, confirmed=0, pending_removed=0)


def test_after_commit_crash_reconciles_without_duplicate(tmp_path: Path) -> None:
    state = {"armed": False}
    store, audit, job_id, view = _setup(
        tmp_path, fault_hook=_armed_crash_hook(state, "after_commit")
    )
    payload = _payload(view, _result(view))
    state["armed"] = True
    with pytest.raises(SimulatedCrash):
        store.commit_extraction(
            job_id,
            key="extract-1",
            actor="worker",
            pages=_pages(),
            payload=payload,
        )
    state["armed"] = False
    store.close()

    store2, _, _ = fx.workspace(tmp_path)
    assert store2.get_job(job_id).state is S.EXTRACTED
    assert _rows(store2, "job_pages") == 2
    assert _rows(store2, "job_payloads") == 1
    assert store2.transitions(job_id)[-1].confirmed is False
    assert store2.reconcile() == ReconcileResult(aborted=0, confirmed=1, pending_removed=0)
    assert all(t.confirmed for t in store2.transitions(job_id))

    out = store2.commit_extraction(
        job_id,
        key="extract-1",
        actor="worker",
        pages=_pages(),
        payload=payload,
    )
    assert out.state is S.EXTRACTED
    assert len(store2.transitions(job_id)) == 3
    assert store2.reconcile() == ReconcileResult(aborted=0, confirmed=0, pending_removed=0)


def test_confirmation_pending_is_resolved_by_same_key(tmp_path: Path) -> None:
    state = {"armed": False}
    store, audit, job_id, view = _setup(
        tmp_path, fault_hook=_armed_crash_hook(state, "after_confirm_append")
    )
    payload = _payload(view, _result(view))
    state["armed"] = True
    with pytest.raises(SimulatedCrash):
        store.commit_extraction(
            job_id,
            key="extract-1",
            actor="worker",
            pages=_pages(),
            payload=payload,
        )
    state["armed"] = False
    store.close()

    store2, _, _ = fx.workspace(tmp_path)
    assert store2.get_job(job_id).state is S.EXTRACTED
    assert store2.transitions(job_id)[-1].confirmed is False
    out = store2.commit_extraction(
        job_id,
        key="extract-1",
        actor="worker",
        pages=_pages(),
        payload=payload,
    )
    assert out.state is S.EXTRACTED
    assert all(t.confirmed for t in store2.transitions(job_id))
    assert len(store2.transitions(job_id)) == 3
    assert store2.reconcile() == ReconcileResult(aborted=0, confirmed=0, pending_removed=0)


def test_audit_log_never_contains_page_text(tmp_path: Path) -> None:
    marker = "UNIQUE_AUDIT_MARKER_7f3a91"
    store, audit, job_id, view = _setup(tmp_path)
    _, _, _, _ = _commit(store, job_id, view, key="extract-1", text=marker)

    assert marker.encode() not in audit.path.read_bytes()
    view_out = store.get_extraction(job_id)
    loaded = load_extraction(view_out.payload, expected_sha256=view_out.payload_sha256)
    assert marker in loaded.pages[0].text
    assert _rows(store, "job_pages") == 2
    assert _rows(store, "job_payloads") == 1


@pytest.mark.parametrize(
    "name,script,expected_reason,expected_page_reason",
    [
        ("crash", "import sys\nsys.exit(3)\n", JobReason.WORKER_INTERRUPTED, "worker_crashed"),
        (
            "limit",
            'import json\nprint(json.dumps({"status":"error","reason":"output_limit_exceeded",'
            '"type":"OutputLimitExceeded","limit_name":"words_per_page","actual":999999,'
            '"maximum":200000}), flush=True)\nraise SystemExit(1)\n',
            JobReason.STAGE_ERROR,
            "output_limit_exceeded",
        ),
        (
            "pages",
            'import json\nprint(json.dumps({"status":"error","reason":"page_count_mismatch",'
            '"type":"PageCountMismatch"}), flush=True)\nraise SystemExit(1)\n',
            JobReason.STAGE_ERROR,
            "page_count_mismatch",
        ),
        ("silent", "raise SystemExit(0)\n", JobReason.WORKER_INTERRUPTED, "worker_crashed"),
    ],
)
def test_supervisor_worker_failures_commit_failed_without_payload(
    tmp_path: Path,
    name: str,
    script: str,
    expected_reason: JobReason,
    expected_page_reason: str,
) -> None:
    store, audit, job_id, view = _setup(tmp_path)
    script_path = tmp_path / "worker.py"
    script_path.write_text(script)
    supervisor = PdfExtractionSupervisor(
        store,
        timeout=5,
        worker_command=(sys.executable, str(script_path)),
    )

    out = supervisor.run(
        job_id,
        _input_path(tmp_path, job_id, view),
        key=f"extract-{name}",
    )

    assert out.job.state is S.FAILED
    assert store.transitions(job_id)[-1].reason is expected_reason
    rows = store._conn.execute(
        "SELECT decision, reason_code FROM job_pages ORDER BY page"
    ).fetchall()
    assert len(rows) == 2
    assert all(
        decision == "UNUSABLE" and reason == expected_page_reason for decision, reason in rows
    )
    assert _rows(store, "job_payloads") == 0
    with pytest.raises(ExtractionNotFound):
        store.get_extraction(job_id)
    assert store.reconcile() == ReconcileResult(aborted=0, confirmed=0, pending_removed=0)


def test_supervisor_timeout_kills_worker_and_commits_failure(tmp_path: Path) -> None:
    store, audit, job_id, view = _setup(tmp_path)
    script_path = tmp_path / "slow.py"
    script_path.write_text("import time\ntime.sleep(30)\n")
    supervisor = PdfExtractionSupervisor(
        store,
        timeout=0.5,
        worker_command=(sys.executable, str(script_path)),
    )

    out = supervisor.run(
        job_id,
        _input_path(tmp_path, job_id, view),
        key="extract-timeout",
    )

    assert out.job.state is S.FAILED
    assert store.transitions(job_id)[-1].reason is JobReason.WORKER_INTERRUPTED
    rows = store._conn.execute(
        "SELECT decision, reason_code FROM job_pages ORDER BY page"
    ).fetchall()
    assert len(rows) == 2
    assert all(reason == "timeout" for _, reason in rows)
    assert _rows(store, "job_payloads") == 0
    with pytest.raises(ExtractionNotFound):
        store.get_extraction(job_id)
    assert store.reconcile() == ReconcileResult(aborted=0, confirmed=0, pending_removed=0)


_SLOW_COPY_WORKER = """
import argparse
import json
import os
import stat
import sys
import time
from pathlib import Path

sys.path.insert(0, os.environ["ARTICLAW_REPO_ROOT"])
from core.pdf.worker import _verified_input_copy


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--size", required=True, type=int)
    parser.add_argument("--pages", required=True, type=int)
    parser.add_argument("--limits-json", required=True)
    parser.add_argument("--worker-lock", default=None)
    parser.add_argument("--worker-deadline", type=float, default=None)
    parser.add_argument("--work-root", required=True)
    args = parser.parse_args()
    with _verified_input_copy(
        Path(args.input), args.sha256, args.size, Path(args.work_root)
    ) as copy:
        if os.name == "posix":
            assert stat.S_IMODE(Path(args.work_root).stat().st_mode) == 0o700
            assert stat.S_IMODE(copy.stat().st_mode) == 0o600
        Path(os.environ["T009_OBSERVED"]).write_text(
            json.dumps({"copy": str(copy), "work_root": str(args.work_root)})
        )
        time.sleep(30)


if __name__ == "__main__":
    main()
"""


def test_supervisor_timeout_hard_kill_removes_job_scoped_copy(tmp_path: Path, monkeypatch) -> None:
    _require_pdfminer()
    store, audit, job_id, view = _setup(tmp_path)
    scratch = tmp_path / "jobs" / job_id / "scratch"
    scratch.mkdir(mode=0o700, exist_ok=True)
    observed = tmp_path / "observed.json"
    monkeypatch.setenv("ARTICLAW_REPO_ROOT", str(Path(__file__).resolve().parents[2]))
    monkeypatch.setenv("T009_OBSERVED", str(observed))
    script_path = tmp_path / "slow_copy_worker.py"
    script_path.write_text(_SLOW_COPY_WORKER)
    supervisor = PdfExtractionSupervisor(
        store,
        timeout=2,
        worker_command=(sys.executable, str(script_path)),
    )

    out = supervisor.run(
        job_id,
        _input_path(tmp_path, job_id, view),
        key="extract-hard-kill",
    )

    assert out.job.state is S.FAILED
    assert store.transitions(job_id)[-1].reason is JobReason.WORKER_INTERRUPTED
    observed_data = json.loads(observed.read_text())
    copy_path = Path(observed_data["copy"])
    work_root = Path(observed_data["work_root"])
    assert work_root.parent == scratch
    assert work_root in copy_path.parents
    assert copy_path.parent.name.startswith("copy-")
    assert not work_root.exists()
    assert list(scratch.iterdir()) == []


_SUCCESS_WORKER = """
import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, os.environ["ARTICLAW_REPO_ROOT"])
from core.pdf.limits import ExtractionLimits
from core.pdf.worker import run_extraction_worker


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--size", required=True, type=int)
    parser.add_argument("--pages", required=True, type=int)
    parser.add_argument("--limits-json", required=True)
    parser.add_argument("--worker-lock", default=None)
    parser.add_argument("--worker-deadline", type=float, default=None)
    parser.add_argument("--work-root", required=True)
    args = parser.parse_args()
    result = run_extraction_worker(
        Path(args.input),
        input_sha256=args.sha256,
        input_size=args.size,
        expected_page_count=args.pages,
        limits=ExtractionLimits(**json.loads(args.limits_json)),
        work_root=Path(args.work_root),
    )
    print(
        json.dumps({"status": "ok", "result": result.to_dict()}, separators=(",", ":")),
        flush=True,
    )


if __name__ == "__main__":
    main()
"""


def test_supervisor_cleanup_failure_is_visible_and_reconcilable(
    tmp_path: Path, monkeypatch
) -> None:
    _require_pdfminer()
    store, audit, job_id, view = _setup(tmp_path)
    scratch = tmp_path / "jobs" / job_id / "scratch"
    monkeypatch.setenv("ARTICLAW_REPO_ROOT", str(Path(__file__).resolve().parents[2]))
    script_path = tmp_path / "success_worker.py"
    script_path.write_text(_SUCCESS_WORKER)
    supervisor = PdfExtractionSupervisor(
        store,
        timeout=10,
        worker_command=(sys.executable, str(script_path)),
    )

    real_rmtree = supervisor_module.shutil.rmtree
    calls = 0

    def flaky_rmtree(path: Path) -> None:
        nonlocal calls
        calls += 1
        if calls <= 2:
            raise PermissionError("injected cleanup failure")
        real_rmtree(path)

    monkeypatch.setattr(supervisor_module.shutil, "rmtree", flaky_rmtree)

    out = supervisor.run(
        job_id,
        _input_path(tmp_path, job_id, view),
        key="extract-cleanup-failure",
    )
    assert out.job.state is S.EXTRACTED
    assert out.cleanup_error is not None
    leftovers = [p for p in scratch.iterdir() if p.name.startswith("t009-worker-")]
    assert len(leftovers) == 1
    assert out.cleanup_error.work_root == leftovers[0]

    # The first reconciliation also reports the injected failure; the next one recovers.
    failed = reconcile_job_scratch(store, job_id, active_work_roots=())
    assert failed.removed == ()
    assert len(failed.errors) == 1
    assert failed.errors[0].work_root == leftovers[0]

    recovered = reconcile_job_scratch(store, job_id, active_work_roots=())
    assert [p.name for p in recovered.removed] == [leftovers[0].name]
    assert recovered.errors == ()
    assert list(scratch.glob("t009-worker-*")) == []


@pytest.mark.parametrize("bad_job_id", ["../outside", "a/b", ""])
def test_reconcile_rejects_invalid_job_id(tmp_path: Path, bad_job_id: str) -> None:
    store, audit, job_id, view = _setup(tmp_path)
    outside_scratch = tmp_path / "outside" / "scratch"
    outside_scratch.mkdir(parents=True)
    outside_root = outside_scratch / ("t009-worker-" + "a" * 32)
    outside_root.mkdir()
    with pytest.raises(InvalidJobRequest):
        reconcile_job_scratch(store, bad_job_id, active_work_roots=())
    assert outside_root.exists()


@pytest.mark.skipif(os.name == "nt", reason="symlink creation requires privileges")
def test_reconcile_rejects_scratch_symlink_escape(tmp_path: Path) -> None:
    store, audit, job_id, view = _setup(tmp_path)
    scratch = tmp_path / "jobs" / job_id / "scratch"
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_root = outside / ("t009-worker-" + "b" * 32)
    outside_root.mkdir()
    if scratch.exists():
        scratch.rmdir()
    os.symlink(outside, scratch, target_is_directory=True)
    result = reconcile_job_scratch(store, job_id, active_work_roots=())
    assert result.removed == ()
    assert len(result.errors) == 1
    assert outside_root.exists()


def test_reconcile_leaves_live_worker_root_alone(tmp_path: Path, monkeypatch) -> None:
    _require_pdfminer()
    store, audit, job_id, view = _setup(tmp_path)
    scratch = tmp_path / "jobs" / job_id / "scratch"
    observed = tmp_path / "observed.json"
    monkeypatch.setenv("ARTICLAW_REPO_ROOT", str(Path(__file__).resolve().parents[2]))
    monkeypatch.setenv("T009_OBSERVED", str(observed))
    script_path = tmp_path / "slow_copy_worker.py"
    script_path.write_text(_SLOW_COPY_WORKER)
    supervisor = PdfExtractionSupervisor(
        store,
        timeout=3,
        worker_command=(sys.executable, str(script_path)),
    )
    result_holder: dict[str, ScratchReconciliationResult] = {}
    live_root_holder: dict[str, Path] = {}
    live_exists_holder: dict[str, bool] = {}
    reconcile_errors: list[BaseException] = []

    def reconcile_worker() -> None:
        try:
            deadline = time.monotonic() + 10
            while not observed.exists() and time.monotonic() < deadline:
                time.sleep(0.02)
            assert observed.exists(), "live worker did not start"
            live_root = Path(json.loads(observed.read_text())["work_root"])
            assert live_root.parent == scratch
            result = supervisor.reconcile_scratch(job_id)
            assert result.removed == ()
            assert result.skipped == (live_root,)
            assert result.errors == ()
            assert live_root.exists()
            live_root_holder["root"] = live_root
            live_exists_holder["exists"] = True
            result_holder["result"] = result
        except BaseException as exc:  # noqa: BLE001 - test diagnostics
            reconcile_errors.append(exc)

    reconcile_thread = threading.Thread(target=reconcile_worker, daemon=True)
    reconcile_thread.start()
    out = supervisor.run(job_id, _input_path(tmp_path, job_id, view), key="extract-live")
    reconcile_thread.join(timeout=10)
    assert not reconcile_thread.is_alive()
    assert reconcile_errors == []
    assert "result" in result_holder
    assert "root" in live_root_holder
    assert live_exists_holder["exists"] is True
    assert out.cleanup_error is None
    assert not live_root_holder["root"].exists()


def test_second_process_reconcile_leaves_live_worker_root_alone(
    tmp_path: Path, monkeypatch
) -> None:
    _require_pdfminer()
    store, audit, job_id, view = _setup(tmp_path)
    observed = tmp_path / "observed.json"
    monkeypatch.setenv("ARTICLAW_REPO_ROOT", str(Path(__file__).resolve().parents[2]))
    monkeypatch.setenv("T009_OBSERVED", str(observed))
    script_path = tmp_path / "slow_copy_worker.py"
    script_path.write_text(_SLOW_COPY_WORKER)
    supervisor = PdfExtractionSupervisor(
        store,
        timeout=3,
        worker_command=(sys.executable, str(script_path)),
    )
    child_script = tmp_path / "reconcile_child.py"
    child_script.write_text(
        """import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

from core.pdf.supervisor import reconcile_job_scratch

workspace = Path(sys.argv[1])
job_id = sys.argv[2]
observed = Path(sys.argv[3])
deadline = time.monotonic() + 10
while not observed.exists() and time.monotonic() < deadline:
    time.sleep(0.02)
assert observed.exists(), "live worker did not start"
root = Path(json.loads(observed.read_text())["work_root"])
result = reconcile_job_scratch(
    SimpleNamespace(workspace=workspace), job_id, active_work_roots=()
)
print(
    json.dumps(
        {
            "root": str(root),
            "live_exists": root.exists(),
            "removed": [str(path) for path in result.removed],
            "skipped": [str(path) for path in result.skipped],
            "errors": [str(error) for error in result.errors],
        }
    )
)
"""
    )
    env = {
        **os.environ,
        "ARTICLAW_REPO_ROOT": str(Path(__file__).resolve().parents[2]),
        "PYTHONPATH": str(Path(__file__).resolve().parents[2])
        + os.pathsep
        + os.environ.get("PYTHONPATH", ""),
    }
    child = subprocess.Popen(  # noqa: S603 - test-controlled child script and paths
        [
            sys.executable,
            str(child_script),
            str(store.workspace),
            job_id,
            str(observed),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    out = supervisor.run(job_id, _input_path(tmp_path, job_id, view), key="extract-live-child")
    stdout, stderr = child.communicate(timeout=10)
    assert child.returncode == 0, stderr
    data = json.loads(stdout)
    live_root = Path(data["root"])
    assert data["live_exists"] is True
    assert data["removed"] == []
    assert str(live_root) in data["skipped"]
    assert data["errors"] == []
    assert out.cleanup_error is None
    assert not live_root.exists()


def test_two_concurrent_reconcile_claimants_exactly_one_wins(tmp_path: Path, monkeypatch) -> None:
    _require_pdfminer()
    store, audit, job_id, view = _setup(tmp_path)
    monkeypatch.setenv("ARTICLAW_REPO_ROOT", str(Path(__file__).resolve().parents[2]))
    scratch = tmp_path / "jobs" / job_id / "scratch"
    scratch.mkdir(parents=True, exist_ok=True)
    live_root = scratch / f"t009-worker-{'a' * 32}"
    live_root.mkdir(mode=0o700)
    (live_root / "payload.bin").write_bytes(b"fixture")
    child_script = tmp_path / "claim_child.py"
    child_script.write_text(
        """import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

from core.pdf.supervisor import _reconcile_job_scratch_locked

workspace = Path(sys.argv[1])
job_id = sys.argv[2]
output = Path(sys.argv[3])
hold = float(sys.argv[4])
go = Path(sys.argv[5])
while not go.exists():
    time.sleep(0.01)
result = _reconcile_job_scratch_locked(
    SimpleNamespace(workspace=workspace),
    job_id,
    active_work_roots=(),
    hold_seconds=hold,
)
output.write_text(
    json.dumps(
        {
            "removed": [str(path) for path in result.removed],
            "skipped": [str(path) for path in result.skipped],
            "errors": [str(error) for error in result.errors],
        }
    )
)
"""
    )
    env = {
        **os.environ,
        "ARTICLAW_REPO_ROOT": str(Path(__file__).resolve().parents[2]),
        "PYTHONPATH": str(Path(__file__).resolve().parents[2])
        + os.pathsep
        + os.environ.get("PYTHONPATH", ""),
    }
    go = tmp_path / "claim-go"
    outputs = [tmp_path / "claim-first.json", tmp_path / "claim-second.json"]
    children = [
        subprocess.Popen(  # noqa: S603 - test-controlled child script and paths
            [
                sys.executable,
                str(child_script),
                str(store.workspace),
                job_id,
                str(output),
                "3.0",
                str(go),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        for output in outputs
    ]
    go.write_text("start")
    for child, _output in zip(children, outputs, strict=True):
        _, stderr = child.communicate(timeout=15)
        assert child.returncode == 0, stderr
    results = [json.loads(output.read_text()) for output in outputs]
    winners = [
        result for result in results if live_root in {Path(path) for path in result["removed"]}
    ]
    losers = [
        result for result in results if live_root in {Path(path) for path in result["skipped"]}
    ]
    assert len(winners) == 1
    assert len(losers) == 1
    assert winners[0]["removed"] == [str(live_root)]
    assert losers[0]["removed"] == []
    assert losers[0]["skipped"] == [str(live_root)]
    assert all(result["errors"] == [] for result in results)
    assert not live_root.exists()


_CRASH_WORKER = """
import argparse
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, os.environ["ARTICLAW_REPO_ROOT"])
from core.pdf.locks import JobLock


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--size", required=True, type=int)
    parser.add_argument("--pages", required=True, type=int)
    parser.add_argument("--limits-json", required=True)
    parser.add_argument("--worker-lock", required=True)
    parser.add_argument("--worker-deadline", type=float, default=None)
    parser.add_argument("--work-root", required=True)
    args = parser.parse_args()
    lock = JobLock(Path(args.worker_lock))
    if not lock.acquire():
        print(
            json.dumps(
                {"status": "error", "reason": "configuration_error", "type": "WorkerLockBusy"}
            )
        )
        sys.exit(1)
    Path(os.environ["T009_OBSERVED"]).write_text(
        json.dumps({"work_root": args.work_root, "pid": os.getpid()})
    )
    time.sleep(5)
    lock.release()
    Path(os.environ["T009_DONE"]).write_text("done")


if __name__ == "__main__":
    main()
"""

_CRASH_SUPERVISOR = """
import json
import sys
from pathlib import Path

from tests.support import ingest_fixtures as fx

from core.pdf.supervisor import PdfExtractionSupervisor

workspace = Path(sys.argv[1])
job_id = sys.argv[2]
input_path = Path(sys.argv[3])
worker_script = Path(sys.argv[4])
outcome = Path(sys.argv[5])
store, audit, config = fx.workspace(workspace)
supervisor = PdfExtractionSupervisor(
    store,
    timeout=30,
    worker_command=(sys.executable, str(worker_script)),
)
result = supervisor.run(job_id, input_path, key="crash-test")
outcome.write_text(
    json.dumps(
        {
            "state": result.job.state.value,
            "cleanup_error": str(result.cleanup_error) if result.cleanup_error else None,
        }
    )
)
"""


def test_supervisor_crash_while_worker_active_skips_live_root(tmp_path: Path, monkeypatch) -> None:
    _require_pdfminer()
    store, audit, job_id, view = _setup(tmp_path)
    monkeypatch.setenv("ARTICLAW_REPO_ROOT", str(Path(__file__).resolve().parents[2]))
    observed = tmp_path / "observed.json"
    done = tmp_path / "done.json"
    monkeypatch.setenv("T009_OBSERVED", str(observed))
    monkeypatch.setenv("T009_DONE", str(done))
    worker_script = tmp_path / "crash_worker.py"
    worker_script.write_text(_CRASH_WORKER)
    supervisor_script = tmp_path / "crash_supervisor.py"
    supervisor_script.write_text(_CRASH_SUPERVISOR)
    env = {
        **os.environ,
        "ARTICLAW_REPO_ROOT": str(Path(__file__).resolve().parents[2]),
        "PYTHONPATH": str(Path(__file__).resolve().parents[2])
        + os.pathsep
        + os.environ.get("PYTHONPATH", ""),
    }
    child = subprocess.Popen(  # noqa: S603 - test-controlled child script and paths
        [
            sys.executable,
            str(supervisor_script),
            str(store.workspace),
            job_id,
            str(_input_path(tmp_path, job_id, view)),
            str(worker_script),
            str(tmp_path / "outcome.json"),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    try:
        deadline = time.monotonic() + 10
        while not observed.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert observed.exists(), "worker did not start"
        live_root = Path(json.loads(observed.read_text())["work_root"])
        assert live_root.exists()
        child.kill()
        child.wait(timeout=5)
        assert not done.exists(), "worker should still be active after supervisor death"
        result = reconcile_job_scratch(store, job_id, active_work_roots=())
        assert live_root in result.skipped
        assert result.removed == ()
        assert result.errors == ()
        assert live_root.exists()
        deadline = time.monotonic() + 15
        while not done.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert done.exists(), "worker did not finish after supervisor death"
        result = reconcile_job_scratch(store, job_id, active_work_roots=())
        assert live_root in result.removed
        assert result.skipped == ()
        assert result.errors == ()
        assert not live_root.exists()
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=5)


def test_supervisor_success_commits_native_pages_and_payload(tmp_path: Path) -> None:
    _require_pdfminer()
    pytest.importorskip("reportlab.pdfgen")
    from reportlab.pdfgen import canvas  # type: ignore[import-untyped]

    raw = tmp_path / "raw.pdf"
    pdf = canvas.Canvas(str(raw), pagesize=(595, 842))
    pdf.drawString(72, 720, "SUPERVISOR DIGITAL ALPHA")
    pdf.showPage()
    pdf.drawString(72, 720, "SUPERVISOR DIGITAL BETA")
    pdf.save()
    data = raw.read_bytes()

    store, audit, job_id, view = _setup(tmp_path, data=data)
    supervisor = PdfExtractionSupervisor(store, timeout=30)
    out = supervisor.run(
        job_id,
        _input_path(tmp_path, job_id, view),
        key="extract-digital",
    )

    assert out.result is not None
    assert out.job.state is S.EXTRACTED
    view_out = store.get_extraction(job_id)
    loaded = load_extraction(view_out.payload, expected_sha256=view_out.payload_sha256)
    assert len(loaded.pages) == 2
    assert all(page.decision == "NATIVE" for page in loaded.pages)
    assert all(len(page.words) > 0 for page in loaded.pages)
    assert _rows(store, "job_pages") == 2
    assert _rows(store, "job_payloads") == 1
    assert store.reconcile() == ReconcileResult(aborted=0, confirmed=0, pending_removed=0)


def test_supervisor_resumes_after_before_commit_crash(tmp_path: Path) -> None:
    _require_pdfminer()
    state = {"armed": False}
    store, audit, job_id, view = _setup(
        tmp_path, fault_hook=_armed_crash_hook(state, "before_commit")
    )
    supervisor = PdfExtractionSupervisor(store, timeout=10)
    state["armed"] = True
    with pytest.raises(SimulatedCrash):
        supervisor.run(
            job_id,
            _input_path(tmp_path, job_id, view),
            key="extract-resume",
        )
    state["armed"] = False
    store.close()

    store2, _, _ = fx.workspace(tmp_path)
    assert store2.get_job(job_id).state is S.INGESTED
    assert _rows(store2, "job_pages") == 0
    assert _rows(store2, "job_payloads") == 0
    assert store2.reconcile().aborted == 1
    supervisor2 = PdfExtractionSupervisor(store2, timeout=10)
    out = supervisor2.run(
        job_id,
        _input_path(tmp_path, job_id, view),
        key="extract-resume",
    )
    assert out.job.state is S.EXTRACTED
    assert _rows(store2, "job_pages") == 2
    assert _rows(store2, "job_payloads") == 1
    assert store2.reconcile() == ReconcileResult(aborted=0, confirmed=0, pending_removed=0)


def test_supervisor_resumes_after_confirmation_pending(tmp_path: Path) -> None:
    _require_pdfminer()
    state = {"armed": False}
    store, audit, job_id, view = _setup(
        tmp_path, fault_hook=_armed_crash_hook(state, "after_confirm_append")
    )
    supervisor = PdfExtractionSupervisor(store, timeout=10)
    state["armed"] = True
    with pytest.raises(SimulatedCrash):
        supervisor.run(
            job_id,
            _input_path(tmp_path, job_id, view),
            key="extract-confirm",
        )
    state["armed"] = False
    store.close()

    store2, _, _ = fx.workspace(tmp_path)
    assert store2.get_job(job_id).state is S.EXTRACTED
    assert store2.transitions(job_id)[-1].confirmed is False
    supervisor2 = PdfExtractionSupervisor(store2, timeout=10)
    out = supervisor2.run(
        job_id,
        _input_path(tmp_path, job_id, view),
        key="extract-confirm",
    )
    assert out.job.state is S.EXTRACTED
    assert store2.transitions(job_id)[-1].confirmed is True
    assert len(store2.transitions(job_id)) == 3
    assert store2.reconcile() == ReconcileResult(aborted=0, confirmed=0, pending_removed=0)


def test_supervisor_rejects_different_key_on_extracted_job(tmp_path: Path) -> None:
    _require_pdfminer()
    store, audit, job_id, view = _setup(tmp_path)
    _commit(store, job_id, view, key="extract-1")
    before = store.get_extraction(job_id).payload_sha256
    supervisor = PdfExtractionSupervisor(store, timeout=10)

    with pytest.raises(IdempotencyConflict):
        supervisor.run(
            job_id,
            _input_path(tmp_path, job_id, view),
            key="extract-other",
        )

    assert store.get_job(job_id).state is S.EXTRACTED
    assert len(store.transitions(job_id)) == 3
    assert store.get_extraction(job_id).payload_sha256 == before


def _tampered_payload_body(
    view: InputView,
    result: ExtractionResult,
    mutate: Callable[[dict[str, object]], None],
) -> PayloadCommit:
    blob, _ = dump_extraction(result)
    data = json.loads(blob)
    mutate(data)
    body = canonical_json_bytes(data)
    return PayloadCommit(
        view.input_sha256, result.page_count, hashlib.sha256(body).hexdigest(), body
    )


def test_commit_extraction_rejects_payload_body_provenance_mismatch(tmp_path: Path) -> None:
    store, _, job_id, view = _setup(tmp_path)
    result = _result(view)
    pages = _pages()
    for field, value in (
        ("input_sha256", "0" * 64),
        ("page_count", result.page_count + 1),
    ):
        payload = _tampered_payload_body(
            view,
            result,
            lambda data, field=field, value=value: data.__setitem__(field, value),
        )
        with pytest.raises(InvalidJobRequest):
            store.commit_extraction(
                job_id,
                key=f"extract-{field}",
                actor="worker",
                pages=pages,
                payload=payload,
            )
    assert store.get_job(job_id).state is S.INGESTED
    assert _rows(store, "job_pages") == 0
    assert _rows(store, "job_payloads") == 0


def test_get_extraction_rejects_tampered_page_rows_and_payload(tmp_path: Path) -> None:
    store, _, job_id, view = _setup(tmp_path)
    _commit(store, job_id, view)
    store._conn.execute(
        "UPDATE job_pages SET decision = 'OCR' WHERE job_id = ? AND page = 1",
        (job_id,),
    )
    with pytest.raises(JobStoreCorruptError):
        store.get_extraction(job_id)

    store._conn.execute(
        "UPDATE job_pages SET decision = 'NATIVE' WHERE job_id = ? AND page = 1",
        (job_id,),
    )
    tampered = b"tampered payload"
    store._conn.execute(
        "UPDATE job_payloads SET payload = ?, payload_sha256 = ? WHERE job_id = ?",
        (tampered, hashlib.sha256(tampered).hexdigest(), job_id),
    )
    with pytest.raises(JobStoreCorruptError):
        store.get_extraction(job_id)


def test_after_phase1_crash_reconcile_removes_stale_pending(tmp_path: Path) -> None:
    state = {"armed": False}
    store, _, job_id, view = _setup(tmp_path, fault_hook=_armed_crash_hook(state, "after_phase1"))
    payload = _payload(view, _result(view))
    state["armed"] = True
    with pytest.raises(SimulatedCrash):
        store.commit_extraction(
            job_id,
            key="extract-1",
            actor="worker",
            pages=_pages(),
            payload=payload,
        )
    state["armed"] = False
    store.close()

    store2, _, _ = fx.workspace(tmp_path)
    assert store2.get_job(job_id).state is S.INGESTED
    assert _rows(store2, "job_pages") == 0
    assert _rows(store2, "job_payloads") == 0
    assert _rows(store2, "pending_ops") == 1
    assert store2.reconcile() == ReconcileResult(aborted=0, confirmed=0, pending_removed=1)
    assert _rows(store2, "pending_ops") == 0

    out = store2.commit_extraction(
        job_id,
        key="extract-1",
        actor="worker",
        pages=_pages(),
        payload=payload,
    )
    assert out.state is S.EXTRACTED
    assert store2.reconcile() == ReconcileResult(aborted=0, confirmed=0, pending_removed=0)


def test_worker_uses_private_copy_when_input_is_replaced(tmp_path: Path, monkeypatch) -> None:
    _require_pdfminer()
    original = fx.pdf(2)
    replacement = fx.pdf(3)
    path = tmp_path / "input.pdf"
    path.write_bytes(original)
    sha = hashlib.sha256(original).hexdigest()
    scratch = tmp_path / "jobs" / "job" / "scratch"
    work_root = scratch / "t009-worker-test"
    work_root.mkdir(mode=0o700, parents=True)
    real_extract = worker_module.extract_pages

    def racing(pdf_path: Path, **kwargs: object) -> ExtractionResult:
        assert work_root in pdf_path.parents
        if os.name == "posix":
            assert stat.S_IMODE(work_root.stat().st_mode) == 0o700
            assert stat.S_IMODE(pdf_path.stat().st_mode) == 0o600
        assert hashlib.sha256(pdf_path.read_bytes()).hexdigest() == sha
        path.write_bytes(replacement)
        return real_extract(pdf_path, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(worker_module, "extract_pages", racing)
    result = worker_module.run_extraction_worker(
        path,
        input_sha256=sha,
        input_size=len(original),
        expected_page_count=2,
        limits=ExtractionLimits(),
        work_root=work_root,
    )
    assert result.page_count == 2
    assert list(work_root.iterdir()) == []


def test_worker_cli_json_contract(tmp_path: Path) -> None:
    _require_pdfminer()
    data = fx.pdf(2)
    path = tmp_path / "input.pdf"
    path.write_bytes(data)
    sha = hashlib.sha256(data).hexdigest()
    limits = json.dumps(asdict(ExtractionLimits()))
    work_root = tmp_path / "work-root"
    work_root.mkdir(mode=0o700)
    base = [
        sys.executable,
        "-m",
        "core.pdf.worker",
        "--input",
        str(path),
        "--sha256",
        sha,
        "--size",
        str(len(data)),
        "--pages",
        "2",
        "--limits-json",
        limits,
        "--work-root",
        str(work_root),
    ]

    ok = subprocess.run(base, capture_output=True, text=True)  # noqa: S603
    assert ok.returncode == 0
    payload = json.loads(ok.stdout)
    assert payload["status"] == "ok"
    assert payload["result"]["page_count"] == 2
    assert list(work_root.iterdir()) == []

    bad = list(base)
    bad[bad.index("--sha256") + 1] = "0" * 64
    failed = subprocess.run(bad, capture_output=True, text=True)  # noqa: S603
    assert failed.returncode == 1
    error = json.loads(failed.stdout)
    assert error["status"] == "error"
    assert error["reason"] == "input_unavailable"


_PROBE_LOCK = """
import sys
from pathlib import Path
from core.pdf.locks import JobLock
raise SystemExit(0 if JobLock(Path(sys.argv[1])).acquire() else 1)
"""

_REAL_SUPERVISOR_CHILD = """
import json
import sys
from pathlib import Path

from tests.support import ingest_fixtures as fx

from core.pdf.supervisor import PdfExtractionSupervisor

workspace = Path(sys.argv[1])
job_id = sys.argv[2]
input_path = Path(sys.argv[3])
outcome = Path(sys.argv[4])
store, audit, config = fx.workspace(workspace)
supervisor = PdfExtractionSupervisor(store, timeout=30)
result = supervisor.run(job_id, input_path, key="spawn-gap")
outcome.write_text(json.dumps({"state": result.job.state.value}))
"""

_DEADLINE_SUPERVISOR_CHILD = """
import json
import sys
from pathlib import Path

from tests.support import ingest_fixtures as fx

from core.pdf.supervisor import PdfExtractionSupervisor

workspace = Path(sys.argv[1])
job_id = sys.argv[2]
input_path = Path(sys.argv[3])
outcome = Path(sys.argv[4])
store, audit, config = fx.workspace(workspace)
supervisor = PdfExtractionSupervisor(store, timeout=2)
result = supervisor.run(job_id, input_path, key="deadline-test")
outcome.write_text(json.dumps({"state": result.job.state.value}))
"""


def test_real_worker_holds_worker_lock_during_extraction(tmp_path: Path) -> None:
    _require_pdfminer()
    store, audit, job_id, view = _setup(tmp_path)
    work_root = tmp_path / "work-root"
    work_root.mkdir(mode=0o700)
    (work_root / "attempt.json").write_text(
        json.dumps({"work_root": str(work_root)}, separators=(",", ":")),
        encoding="utf-8",
    )
    lock_path = tmp_path / "worker.lock"
    env = {
        **os.environ,
        "ARTICLAW_REPO_ROOT": str(Path(__file__).resolve().parents[2]),
        "PYTHONPATH": str(Path(__file__).resolve().parents[2])
        + os.pathsep
        + os.environ.get("PYTHONPATH", ""),
        "ARTICLAW_TEST_WORKER_LOCK_HOLD_SECONDS": "4.0",
    }
    command = [
        sys.executable,
        "-m",
        "core.pdf.worker",
        "--input",
        str(_input_path(tmp_path, job_id, view)),
        "--sha256",
        view.input_sha256,
        "--size",
        str(view.size_bytes),
        "--pages",
        str(view.page_count),
        "--limits-json",
        json.dumps(asdict(ExtractionLimits()), separators=(",", ":")),
        "--worker-lock",
        str(lock_path),
        "--work-root",
        str(work_root),
    ]
    proc = subprocess.Popen(  # noqa: S603 - test-controlled command and paths
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    try:
        time.sleep(1.0)
        busy = False
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and proc.poll() is None:
            probe = subprocess.run(  # noqa: S603 - test-controlled probe
                [sys.executable, "-c", _PROBE_LOCK, str(lock_path)],
                env=env,
                capture_output=True,
                text=True,
            )
            if probe.returncode != 0:
                busy = True
                break
            time.sleep(0.1)
        assert busy, "real worker did not hold the worker lock during extraction"
        proc.wait(timeout=15)
        assert proc.returncode == 0, proc.stderr
        probe_after = subprocess.run(  # noqa: S603 - test-controlled probe
            [sys.executable, "-c", _PROBE_LOCK, str(lock_path)],
            env=env,
            capture_output=True,
            text=True,
        )
        assert probe_after.returncode == 0, "worker lock was not released after exit"
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def test_supervisor_crash_before_worker_lock_aborts_real_worker(
    tmp_path: Path, monkeypatch
) -> None:
    _require_pdfminer()
    store, audit, job_id, view = _setup(tmp_path)
    monkeypatch.setenv("ARTICLAW_REPO_ROOT", str(Path(__file__).resolve().parents[2]))
    monkeypatch.setenv("ARTICLAW_TEST_WORKER_LOCK_DELAY_SECONDS", "5.0")
    supervisor_script = tmp_path / "real_supervisor.py"
    supervisor_script.write_text(_REAL_SUPERVISOR_CHILD)
    env = {
        **os.environ,
        "ARTICLAW_REPO_ROOT": str(Path(__file__).resolve().parents[2]),
        "PYTHONPATH": str(Path(__file__).resolve().parents[2])
        + os.pathsep
        + os.environ.get("PYTHONPATH", ""),
        "ARTICLAW_TEST_WORKER_LOCK_DELAY_SECONDS": "5.0",
    }
    child = subprocess.Popen(  # noqa: S603 - test-controlled child script and paths
        [
            sys.executable,
            str(supervisor_script),
            str(store.workspace),
            job_id,
            str(_input_path(tmp_path, job_id, view)),
            str(tmp_path / "outcome.json"),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    scratch = tmp_path / "jobs" / job_id / "scratch"
    root: Path | None = None
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        candidates = list(scratch.glob("t009-worker-*")) if scratch.exists() else []
        if candidates:
            candidate = candidates[0]
            if (candidate / "attempt.json").exists():
                root = candidate
                break
        time.sleep(0.02)
    assert root is not None, "supervisor did not create the attempt root/marker"
    # The real worker is in its pre-lock delay; ensure worker.lock is free before the
    # supervisor is killed and the scratch is reconciled.
    lock_path = store.workspace / "jobs" / job_id / "worker.lock"
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        probe = subprocess.run(  # noqa: S603 - test-controlled probe
            [sys.executable, "-c", _PROBE_LOCK, str(lock_path)],
            env=env,
            capture_output=True,
            text=True,
        )
        if probe.returncode == 0:
            break
        time.sleep(0.05)
    else:
        raise AssertionError("real worker was not in the pre-lock window")
    # The real worker is still before the lock (5s test delay); kill the supervisor.
    child.kill()
    child.wait(timeout=5)
    result = reconcile_job_scratch(store, job_id, active_work_roots=())
    assert root in result.removed
    assert result.errors == ()
    # The real worker wakes after the delay, acquires the lock, sees the marker gone,
    # and exits without recreating the root.
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        probe = subprocess.run(  # noqa: S603 - test-controlled probe
            [sys.executable, "-c", _PROBE_LOCK, str(lock_path)],
            env=env,
            capture_output=True,
            text=True,
        )
        if probe.returncode == 0 and not root.exists():
            break
        time.sleep(0.05)
    assert not root.exists(), "real worker recreated the attempt root after cleanup"


def test_reconcile_skips_root_while_supervisor_active_and_worker_starting(
    tmp_path: Path, monkeypatch
) -> None:
    _require_pdfminer()
    store, audit, job_id, view = _setup(tmp_path)
    monkeypatch.setenv("ARTICLAW_REPO_ROOT", str(Path(__file__).resolve().parents[2]))
    monkeypatch.setenv("ARTICLAW_TEST_WORKER_LOCK_DELAY_SECONDS", "5.0")
    supervisor_script = tmp_path / "real_supervisor.py"
    supervisor_script.write_text(_REAL_SUPERVISOR_CHILD)
    env = {
        **os.environ,
        "ARTICLAW_REPO_ROOT": str(Path(__file__).resolve().parents[2]),
        "PYTHONPATH": str(Path(__file__).resolve().parents[2])
        + os.pathsep
        + os.environ.get("PYTHONPATH", ""),
        "ARTICLAW_TEST_WORKER_LOCK_DELAY_SECONDS": "5.0",
    }
    child = subprocess.Popen(  # noqa: S603 - test-controlled child script and paths
        [
            sys.executable,
            str(supervisor_script),
            str(store.workspace),
            job_id,
            str(_input_path(tmp_path, job_id, view)),
            str(tmp_path / "outcome.json"),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    scratch = tmp_path / "jobs" / job_id / "scratch"
    root: Path | None = None
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        candidates = list(scratch.glob("t009-worker-*")) if scratch.exists() else []
        if candidates and (candidates[0] / "attempt.json").exists():
            root = candidates[0]
            break
        time.sleep(0.02)
    assert root is not None, "supervisor did not create the attempt root/marker"
    # The worker is in its pre-lock delay: worker.lock is free, but the supervisor
    # is alive and holds active.lock. Cleanup must not remove the root.
    lock_path = store.workspace / "jobs" / job_id / "worker.lock"
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        probe = subprocess.run(  # noqa: S603 - test-controlled probe
            [sys.executable, "-c", _PROBE_LOCK, str(lock_path)],
            env=env,
            capture_output=True,
            text=True,
        )
        if probe.returncode == 0:
            break
        time.sleep(0.05)
    else:
        raise AssertionError("real worker was not in the pre-lock window")
    result = reconcile_job_scratch(store, job_id, active_work_roots=())
    assert root in result.skipped, (
        "cleanup removed or did not skip the root while a supervisor was active"
    )
    assert root.exists(), "cleanup removed the work root while the supervisor was running"
    # Let the supervisor/worker finish; the supervisor cleans up the root.
    child.wait(timeout=20)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and root.exists():
        time.sleep(0.1)
    assert not root.exists(), "work root was not cleaned after the supervisor/worker finished"


def test_real_worker_aborts_when_attempt_marker_missing(tmp_path: Path) -> None:
    _require_pdfminer()
    store, audit, job_id, view = _setup(tmp_path)
    work_root = tmp_path / "work-root"
    work_root.mkdir(mode=0o700)
    lock_path = tmp_path / "worker.lock"
    env = {
        **os.environ,
        "ARTICLAW_REPO_ROOT": str(Path(__file__).resolve().parents[2]),
        "PYTHONPATH": str(Path(__file__).resolve().parents[2])
        + os.pathsep
        + os.environ.get("PYTHONPATH", ""),
    }
    command = [
        sys.executable,
        "-m",
        "core.pdf.worker",
        "--input",
        str(_input_path(tmp_path, job_id, view)),
        "--sha256",
        view.input_sha256,
        "--size",
        str(view.size_bytes),
        "--pages",
        str(view.page_count),
        "--limits-json",
        json.dumps(asdict(ExtractionLimits()), separators=(",", ":")),
        "--worker-lock",
        str(lock_path),
        "--work-root",
        str(work_root),
    ]
    proc = subprocess.run(  # noqa: S603 - test-controlled command and paths
        command,
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
    )
    assert proc.returncode == 1, proc.stderr
    payload = json.loads(proc.stdout.strip())
    assert payload["reason"] == "spawn_aborted", payload
    assert "result" not in payload, payload


def test_worker_deadline_stops_hung_real_worker_after_supervisor_crash(
    tmp_path: Path, monkeypatch
) -> None:
    _require_pdfminer()
    store, audit, job_id, view = _setup(tmp_path)
    monkeypatch.setenv("ARTICLAW_REPO_ROOT", str(Path(__file__).resolve().parents[2]))
    monkeypatch.setenv("ARTICLAW_TEST_WORKER_HANG_SECONDS", "60")
    supervisor_script = tmp_path / "deadline_supervisor.py"
    supervisor_script.write_text(_DEADLINE_SUPERVISOR_CHILD)
    env = {
        **os.environ,
        "ARTICLAW_REPO_ROOT": str(Path(__file__).resolve().parents[2]),
        "PYTHONPATH": str(Path(__file__).resolve().parents[2])
        + os.pathsep
        + os.environ.get("PYTHONPATH", ""),
        "ARTICLAW_TEST_WORKER_HANG_SECONDS": "60",
    }
    child = subprocess.Popen(  # noqa: S603 - test-controlled child script and paths
        [
            sys.executable,
            str(supervisor_script),
            str(store.workspace),
            job_id,
            str(_input_path(tmp_path, job_id, view)),
            str(tmp_path / "outcome.json"),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    scratch = tmp_path / "jobs" / job_id / "scratch"
    root: Path | None = None
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        candidates = list(scratch.glob("t009-worker-*")) if scratch.exists() else []
        if candidates:
            candidate = candidates[0]
            if (candidate / "attempt.json").exists():
                root = candidate
                break
        time.sleep(0.02)
    assert root is not None, "supervisor did not start the hung worker"
    # The worker is hanging; kill the supervisor before its 2s timeout.
    child.kill()
    child.wait(timeout=5)
    lock_path = store.workspace / "jobs" / job_id / "worker.lock"
    # The worker deadline is 2.5s, but CI runners can be heavily loaded; give the
    # probe a 20s ceiling so a slow (but live) watchdog is not mistaken for a hang.
    deadline = time.monotonic() + 20
    freed = False
    while time.monotonic() < deadline:
        probe = subprocess.run(  # noqa: S603 - test-controlled probe
            [sys.executable, "-c", _PROBE_LOCK, str(lock_path)],
            env=env,
            capture_output=True,
            text=True,
        )
        if probe.returncode == 0:
            freed = True
            break
        time.sleep(0.1)
    assert freed, "hung worker did not exit by its own worker deadline"
    deadline = time.monotonic() + 10
    result = None
    while time.monotonic() < deadline:
        result = reconcile_job_scratch(store, job_id, active_work_roots=())
        if root in result.removed and result.errors == ():
            break
        time.sleep(0.1)
    assert result is not None and root in result.removed, (
        f"hung worker root was not cleaned up: {result}"
    )
    assert result.errors == ()
    assert not root.exists()


def test_reconcile_never_touches_worker_lock_while_supervisor_holds_job_lock(
    tmp_path: Path, monkeypatch
) -> None:
    store, _audit, job_id, _view = _setup(tmp_path)
    job_dir = store.workspace / "jobs" / job_id
    held = supervisor_module.JobLock(job_dir / "active.lock")
    assert held.acquire()
    attempted: list[str] = []
    real_acquire = supervisor_module.JobLock.acquire

    def recording_acquire(lock) -> bool:
        attempted.append(lock._path.name)
        return real_acquire(lock)

    monkeypatch.setattr(supervisor_module.JobLock, "acquire", recording_acquire)
    try:
        reconcile_job_scratch(store, job_id, active_work_roots=())
    finally:
        held.release()
    assert attempted == ["active.lock"]
