"""T-009 password transport: stdin only, never argv/env/files/logs."""

from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path

import pytest

import core.pdf.supervisor as supervisor_module
from core.ingest.secret import PdfPassword
from core.ingest.service import ingest_pdf
from core.pdf.limits import ExtractionLimits
from core.pdf.supervisor import PdfExtractionSupervisor
from tests.support import ingest_fixtures as fx

FIXTURES = Path("eval/fixtures/synthetic_bank")
TEST_PASSWORD = "synthetic-test-only"  # noqa: S105 - documented synthetic fixture password


def _protected_pdf() -> Path:
    return FIXTURES / "layout_a_protected_001.protected.pdf"


def _truth(pdf_path: Path) -> dict:
    name = pdf_path.name
    for suffix in (".protected.pdf", ".digital.pdf", ".scanned.pdf"):
        if name.endswith(suffix):
            return json.loads(
                pdf_path.with_name(name[: -len(suffix)] + ".truth.json").read_text(encoding="utf-8")
            )
    return json.loads(pdf_path.with_suffix(".truth.json").read_text(encoding="utf-8"))


def test_worker_password_over_stdin_not_in_argv_env_files_or_logs(tmp_path: Path) -> None:
    pdf = _protected_pdf()
    work_root = tmp_path / "work"
    work_root.mkdir()
    command = [
        sys.executable,
        "-m",
        "core.pdf.worker",
        "--input",
        str(pdf),
        "--sha256",
        hashlib.sha256(pdf.read_bytes()).hexdigest(),
        "--size",
        str(pdf.stat().st_size),
        "--pages",
        "1",
        "--limits-json",
        json.dumps(asdict(ExtractionLimits())),
        "--work-root",
        str(work_root),
        "--password-stdin",
    ]
    env = os.environ.copy()
    proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
        command,
        input=TEST_PASSWORD + "\n",
        text=True,
        capture_output=True,
        env=env,
        cwd=Path(__file__).resolve().parents[2],
        check=False,  # noqa: S603 - fixed argv, no shell
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    result = payload["result"]
    assert result["pages"][0]["decision"] == "NATIVE"
    text = " ".join(page["text"] for page in result["pages"])
    assert _truth(pdf)["marker"] in text
    assert TEST_PASSWORD not in " ".join(command)
    assert TEST_PASSWORD not in " ".join(env.values())
    assert TEST_PASSWORD not in proc.stdout
    assert TEST_PASSWORD not in proc.stderr
    for path in work_root.rglob("*"):
        if path.is_file():
            assert TEST_PASSWORD.encode() not in path.read_bytes()


def test_supervisor_password_stdin_extracts_protected_pdf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    store, _audit, config = fx.workspace(root)
    job_id = fx.new_job(store)
    pdf = _protected_pdf()
    view = ingest_pdf(
        store,
        job_id,
        io.BytesIO(pdf.read_bytes()),
        config=config,
        password=PdfPassword(TEST_PASSWORD),
    )
    input_path = root / "jobs" / job_id / "input" / f"{view.input_sha256}.pdf"
    commands: list[tuple[list[str], dict[str, str] | None]] = []
    real_popen = supervisor_module.subprocess.Popen

    def recording_popen(command: list[str], **kwargs: object):
        env = kwargs.get("env")
        commands.append((list(command), env if isinstance(env, dict) else None))
        return real_popen(command, **kwargs)

    monkeypatch.setattr(supervisor_module.subprocess, "Popen", recording_popen)
    supervisor = PdfExtractionSupervisor(store, timeout=30)
    outcome = supervisor.run(
        job_id,
        input_path,
        key=f"extract-{job_id}",
        actor="worker",
        password=PdfPassword(TEST_PASSWORD),
    )
    assert outcome.result.pages[0].decision == "NATIVE"
    text = " ".join(page.text for page in outcome.result.pages)
    assert _truth(pdf)["marker"] in text
    assert any("--password-stdin" in command for command, _ in commands)
    for command, env in commands:
        assert TEST_PASSWORD not in " ".join(command)
        if env is not None:
            assert TEST_PASSWORD not in " ".join(env.values())
    for path in root.rglob("*"):
        if path.is_file():
            assert TEST_PASSWORD.encode() not in path.read_bytes()
