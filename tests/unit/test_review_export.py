"""T-014: the review gate, approval, Excel export and the localhost page. Synthetic data only."""

from __future__ import annotations

import ast
import json
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

pytest.importorskip("reportlab.pdfgen")
openpyxl = pytest.importorskip("openpyxl")

import core.review as review  # noqa: E402
from core.bank.verification import Finding  # noqa: E402
from core.export.xlsx import ExportError, write_statement  # noqa: E402
from core.job_store import JobStore  # noqa: E402
from core.state_machine import IllegalTransition, JobState  # noqa: E402
from core.workflow import open_workspace, prepare_statement  # noqa: E402
from eval.synthetic_bank.fixtures import generate_fixture_set  # noqa: E402
from eval.synthetic_bank.model import TEST_PASSWORD  # noqa: E402
from tools.review_server import ReviewServer, serve  # noqa: E402


@pytest.fixture(scope="module")
def fixtures(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("synth")
    generate_fixture_set(out)
    return out


@pytest.fixture
def ready(tmp_path: Path, fixtures: Path) -> Iterator[tuple[JobStore, str, Path]]:
    store, config = open_workspace(tmp_path / "ws")
    job_id = prepare_statement(store, config, fixtures / "layout_a_001.digital.pdf")
    yield store, job_id, tmp_path / "out.xlsx"
    store.close()


def _approve(store: JobStore, job_id: str, **reasons: str) -> None:
    packet = review.load_review(store, job_id)
    review.submit_review(
        store,
        job_id,
        seen_sha256=packet.sha256,
        reviewed_rows={row.n for row in packet.result.rows},
        reasons={int(k.removeprefix("f")): v for k, v in reasons.items()},
    )


def _state(store: JobStore, job_id: str) -> JobState:
    return store.get_job(job_id).state


@pytest.mark.parametrize("name", ["layout_a_001.digital.pdf", "layout_b_001.digital.pdf"])
def test_reviewed_export_matches_ground_truth(tmp_path: Path, fixtures: Path, name: str) -> None:
    store, config = open_workspace(tmp_path / "ws")
    job_id = prepare_statement(store, config, fixtures / name)
    _approve(store, job_id)
    out = tmp_path / "out.xlsx"
    review.export_approved(store, job_id, out)
    truth = json.loads((fixtures / name.replace("digital.pdf", "truth.json")).read_text())
    rows = list(openpyxl.load_workbook(out).active.iter_rows(values_only=True))
    assert rows[0] == ("Date", "Narration", "Reference", "Debit", "Credit", "Balance")

    def money(value: object) -> Decimal | None:
        return None if value is None else Decimal(str(value)).quantize(Decimal("0.01"))

    got = [(r[0].date().isoformat(), r[1], r[2], *map(money, r[3:])) for r in rows[1:]]
    want = [
        (t["date"], t["description"], t["reference"])
        + tuple(money(t[k]) for k in ("debit", "credit", "balance"))
        for t in truth["transactions"]
    ]
    assert got == want
    assert _state(store, job_id) is JobState.EXPORTED


def test_protected_statement_runs_with_its_password(tmp_path: Path, fixtures: Path) -> None:
    store, config = open_workspace(tmp_path / "ws")
    job_id = prepare_statement(
        store, config, fixtures / "layout_a_protected_001.protected.pdf", password=TEST_PASSWORD
    )
    assert _state(store, job_id) is JobState.NEEDS_REVIEW


def test_unreviewed_row_blocks_approval_and_export(ready: tuple[JobStore, str, Path]) -> None:
    store, job_id, out = ready
    packet = review.load_review(store, job_id)
    with pytest.raises(review.ReviewRefused, match="not reviewed"):
        review.submit_review(
            store,
            job_id,
            seen_sha256=packet.sha256,
            reviewed_rows={row.n for row in packet.result.rows[:-1]},
            reasons={},
        )
    with pytest.raises(review.ReviewRefused):
        review.export_approved(store, job_id, out)
    with pytest.raises(IllegalTransition):
        store.approve_job(job_id, review_sha256=packet.sha256, key="direct")
    assert not out.exists()
    assert _state(store, job_id) is JobState.NEEDS_REVIEW


def test_stale_page_is_refused(ready: tuple[JobStore, str, Path]) -> None:
    store, job_id, _ = ready
    with pytest.raises(review.ReviewRefused, match="changed"):
        review.submit_review(store, job_id, seen_sha256="0" * 64, reviewed_rows={1}, reasons={})


def _with_blocker(monkeypatch: pytest.MonkeyPatch, overridable: bool) -> None:
    real = review.verify_parse_result
    finding = Finding("bank.test", "1", "BLOCKER", overridable, "synthetic blocker", row_n=1)
    monkeypatch.setattr(
        review,
        "verify_parse_result",
        lambda result: replace(real(result), findings=(finding,)),
    )


def test_non_overridable_blocker_cannot_be_exported(
    ready: tuple[JobStore, str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    store, job_id, _ = ready
    _with_blocker(monkeypatch, overridable=False)
    with pytest.raises(review.ReviewRefused, match="cannot be overridden"):
        _approve(store, job_id, f0="checked against the statement")
    assert _state(store, job_id) is JobState.NEEDS_REVIEW


def test_override_needs_a_clean_typed_reason(
    ready: tuple[JobStore, str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    store, job_id, _ = ready
    _with_blocker(monkeypatch, overridable=True)
    with pytest.raises(review.ReviewRefused, match="typed reason"):
        _approve(store, job_id)
    with pytest.raises(review.ReviewRefused, match="account or ID"):
        _approve(store, job_id, f0="account 123456789012")
    _approve(store, job_id, f0="confirmed against the statement")
    assert _state(store, job_id) is JobState.APPROVED
    audit = (store.workspace / "audit.log").read_text()
    assert "review.override" in audit
    assert "confirmed against the statement" in audit


def test_existing_output_is_never_replaced(ready: tuple[JobStore, str, Path]) -> None:
    store, job_id, out = ready
    _approve(store, job_id)
    out.write_bytes(b"keep me")
    with pytest.raises(review.ReviewRefused, match="already exists"):
        review.export_approved(store, job_id, out)
    assert out.read_bytes() == b"keep me"
    assert _state(store, job_id) is JobState.APPROVED


def test_failed_write_leaves_no_file(
    ready: tuple[JobStore, str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    store, job_id, out = ready
    _approve(store, job_id)

    def boom(*_: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("os.link", boom)
    with pytest.raises(ExportError):
        review.export_approved(store, job_id, out)
    assert not out.exists()
    assert not list(out.parent.glob(".partial-*"))
    assert _state(store, job_id) is JobState.APPROVED


def test_narration_is_never_a_formula(
    ready: tuple[JobStore, str, Path],
) -> None:
    store, job_id, out = ready
    row = review.load_review(store, job_id).result.rows[0]
    texts = ["=1+1", "+1", "-1", "@SUM(A1)", 'a<b & "c"']
    write_statement([replace(row, description=t, date=date(2026, 1, 1)) for t in texts], out)
    cells = [r[1] for r in openpyxl.load_workbook(out).active.iter_rows(min_row=2)]
    assert [c.value for c in cells] == texts
    assert all(c.data_type != "f" and c.quotePrefix for c in cells)


def test_only_the_review_gate_calls_approve_job() -> None:
    root = Path(__file__).resolve().parents[2]
    callers = {
        path.relative_to(root).as_posix()
        for folder in ("core", "tools")
        for path in (root / folder).rglob("*.py")
        for node in ast.walk(ast.parse(path.read_text("utf-8")))
        if isinstance(node, ast.Attribute) and node.attr == "approve_job"
    }
    assert callers == {"core/review.py"}


def _request(
    url: str,
    data: dict[str, object] | None = None,
    host: str | None = None,
    origin: str | None = None,
) -> tuple[int, str]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    body = None if data is None else urllib.parse.urlencode(data, doseq=True).encode()
    request = urllib.request.Request(  # noqa: S310 (localhost)
        url, data=body, headers={k: v for k, v in (("Host", host), ("Origin", origin)) if v}
    )
    try:
        with opener.open(request, timeout=30) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode()


def test_page_is_local_token_protected_and_exports(tmp_path: Path, fixtures: Path) -> None:
    out = tmp_path / "out.xlsx"
    pdf = fixtures / "layout_a_001.digital.pdf"
    ready_box: dict[str, ReviewServer] = {}
    started = threading.Event()

    def run() -> None:  # the store's SQLite connection belongs to the serving thread
        store, config = open_workspace(tmp_path / "ws")
        job_id = prepare_statement(store, config, pdf)
        with ReviewServer(store, job_id, pdf, out) as server:
            ready_box["server"] = server
            started.set()
            serve(server)
        store.close()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert started.wait(60)
    server = ready_box["server"]
    assert server.server_address[0] == "127.0.0.1"
    base = f"http://127.0.0.1:{server.server_port}"
    assert _request(f"{base}/")[0] == 403
    assert _request(f"{base}/?t=wrong")[0] == 403
    assert _request(server.url, host="evil.example")[0] == 403
    status, page = _request(server.url)
    assert status == 200
    sha = re.search(r'name="sha" value="(\w+)"', page).group(1)  # type: ignore[union-attr]
    rows = re.findall(r'name="row" value="(\d+)"', page)
    submit = f"{base}/submit?t={server.token}"
    assert _request(submit, {"sha": sha, "row": rows}, origin="http://evil.example")[0] == 403
    assert not out.exists()
    status, page = _request(submit, {"sha": sha, "row": rows[:-1]}, origin=base)
    assert status == 422
    assert "not reviewed" in page
    assert not out.exists()
    assert _request(submit, {"sha": sha, "row": rows})[0] == 200
    thread.join(30)
    assert out.is_file()
    assert Path(f"{out}.manifest.json").is_file()


@pytest.mark.parametrize("failing", ["manifest", "audit", "state"])
def test_a_failed_export_leaves_nothing_and_can_be_retried(
    ready: tuple[JobStore, str, Path], monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    store, job_id, out = ready
    _approve(store, job_id)

    def boom(*_: object, **__: object) -> None:
        raise OSError("synthetic failure")

    with monkeypatch.context() as patch:
        if failing == "manifest":
            patch.setattr(review, "write_new_file", boom)
        elif failing == "audit":
            patch.setattr(store, "record_review_event", boom)
        else:
            patch.setattr(store, "advance_stage", boom)
        with pytest.raises(review.ReviewRefused, match="nothing was exported"):
            review.export_approved(store, job_id, out)
    assert list(out.parent.glob("out.xlsx*")) == []
    assert _state(store, job_id) is JobState.APPROVED

    review.export_approved(store, job_id, out)
    assert out.is_file()
    assert _state(store, job_id) is JobState.EXPORTED
