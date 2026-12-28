"""Tests for the explicit OCRia install/audit tool (no real install or model pull)."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

from core.audit import AuditLog, verify_chain

REPO = Path(__file__).resolve().parents[2]
TOOL = REPO / "tools" / "install_ocria.py"


def _load_tool():
    spec = importlib.util.spec_from_file_location("install_ocria_under_test", TOOL)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(*args: str, input_text: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - fixed argv, no shell
        [sys.executable, str(TOOL), *args],
        cwd=REPO,
        input=input_text,
        text=True,
        capture_output=True,
        check=False,
    )


def test_install_ocria_dry_run_prints_notice_and_plan(tmp_path: Path) -> None:
    audit_log = tmp_path / "audit.jsonl"
    result = _run(
        "--dry-run",
        "--audit-log",
        str(audit_log),
    )

    assert result.returncode == 0, result.stderr
    assert "Apache-2.0" in result.stdout
    assert "Open RAIL-M" in result.stdout
    assert "2.26.0" in result.stdout
    assert "1.5.2" in result.stdout
    assert "no changes made" in result.stdout
    assert not audit_log.exists()


def test_install_ocria_refuses_without_confirmation(tmp_path: Path) -> None:
    model = tmp_path / "model.bin"
    model.write_bytes(b"not a real model")
    audit_log = tmp_path / "audit.jsonl"

    result = _run(
        "--execute",
        "--model-path",
        str(model),
        "--audit-log",
        str(audit_log),
        input_text="",
    )

    assert result.returncode == 2
    assert "Refusing to proceed" in result.stdout
    assert not audit_log.exists()


def test_install_ocria_audit_event_has_versioned_hashes(tmp_path: Path) -> None:
    tool = _load_tool()
    files = tmp_path / "model"
    files.mkdir()
    (files / "model.onnx").write_bytes(b"first")
    (files / "meta.json").write_text('{"version": "1.5.2"}', encoding="utf-8")
    model_hash = tool._aggregate_tree_hash(files)
    package_hash = "a" * 64

    event = tool._build_audit_event(
        liteparse_version="2.26.0",
        model_version="1.5.2",
        liteparse_hash=package_hash,
        model_hash=model_hash,
    )
    audit_log = tmp_path / "audit.jsonl"
    entry = AuditLog(audit_log).append(event)
    verified = verify_chain(audit_log)

    assert verified.ok
    assert entry.object_hashes["liteparse_2_26_0"] == package_hash
    assert entry.object_hashes["ocria_model_1_5_2"] == model_hash
    assert (
        json.loads(audit_log.read_text(encoding="utf-8").splitlines()[-1])["object_hashes"][
            "liteparse_2_26_0"
        ]
        == package_hash
    )


def test_install_ocria_tree_hash_changes_with_content(tmp_path: Path) -> None:
    tool = _load_tool()
    files = tmp_path / "model"
    files.mkdir()
    (files / "model.onnx").write_bytes(b"first")
    first = tool._aggregate_tree_hash(files)
    (files / "model.onnx").write_bytes(b"second")
    second = tool._aggregate_tree_hash(files)

    assert first != second
    assert len(first) == 64
    assert len(second) == 64
