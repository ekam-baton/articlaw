"""No production code path can approve a job (T-006A: approval belongs to the review task)."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from core.job_store import Stage
from tests.support.job_fixtures import make_store

CORE = Path(__file__).resolve().parents[2] / "core"
JOB_MODULES = ("job_store.py", "dummy_pipeline.py", "migrations.py")


def _imports(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text("utf-8"))):
        if isinstance(node, ast.Import):
            names |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            names.add(node.module or "")
    return names


def test_core_never_imports_tests_or_the_simulated_human() -> None:
    for path in CORE.glob("*.py"):
        for name in _imports(path):
            assert not name.startswith("tests"), (path.name, name)
            assert "simulated_human" not in name, (path.name, name)


def test_no_production_module_writes_an_approved_event() -> None:
    for path in CORE.glob("*.py"):
        if path.name == "state_machine.py":
            continue
        text = path.read_text("utf-8")
        assert "job.transition.approved" not in text, path.name


def test_job_modules_never_reference_the_approved_state_as_a_target() -> None:
    for name in JOB_MODULES:
        tree = ast.parse((CORE / name).read_text("utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr == "APPROVED":
                # only allowed as the *source* of the export step, never as a target
                assert name in ("job_store.py", "dummy_pipeline.py"), name


def test_stage_enum_has_no_approval_stage() -> None:
    assert "approved" not in {s.value for s in Stage}


def test_no_worker_lock_or_thread_code() -> None:
    forbidden = ("threading.Thread", "heartbeat", "fencing", "filelock", "multiprocessing")
    for name in JOB_MODULES:
        text = (CORE / name).read_text("utf-8").lower()
        for word in forbidden:
            assert word.lower() not in text, (name, word)
        # Lease code was removed from scope (O-13); "release" of the worker lock is not it.
        assert not re.search(r"(?<![a-z])lease", text), name


def test_advance_stage_rejects_an_approval_attempt(tmp_path: Path) -> None:
    store, _ = make_store(tmp_path)
    job = store.create_job(key="k1", actor="owner")
    for bad in ("approved", "APPROVED"):
        with pytest.raises(Exception):  # noqa: B017 - any refusal is acceptable
            store.advance_stage(job.job_id, bad, key="x", actor="owner")  # type: ignore[arg-type]
    assert store.get_job(job.job_id).transitions == 1
