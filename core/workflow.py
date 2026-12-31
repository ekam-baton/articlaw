"""W1 synchronous run: one PDF from CREATED to NEEDS_REVIEW (single process, no worker)."""

from __future__ import annotations

import io
import secrets
from pathlib import Path

from core.audit import AuditLog
from core.bank.consumption import parse_job
from core.ingest.limits import InboxPolicy, IngestConfig
from core.ingest.secret import PdfPassword
from core.ingest.service import ingest_pdf
from core.job_store import JobReason, JobStore, Stage
from core.pdf.supervisor import PdfExtractionSupervisor
from core.state_machine import JobState

_POLICY = InboxPolicy(
    max_total_bytes=500_000_000,
    max_pending=200,
    abandoned_after_s=7 * 86400,
    partial_after_s=3600,
)


class RunFailed(Exception):
    """The statement could not be prepared for review. The message holds no document text."""


def open_workspace(root: Path) -> tuple[JobStore, IngestConfig]:
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    config = IngestConfig(root, _POLICY)
    store = JobStore(
        config.workspace_root / "jobs.db",
        AuditLog(config.workspace_root / "audit.log"),
        workspace=config.workspace_root,
    )
    store.reconcile()
    return store, config


def prepare_statement(
    store: JobStore, config: IngestConfig, pdf: Path, *, password: str | None = None
) -> str:
    """Ingest, extract, parse and verify ``pdf``; return the job id waiting for review."""
    run = secrets.token_hex(8)
    data = pdf.read_bytes()
    job_id = store.create_job(key=f"run-{run}", actor="owner").job_id
    view = ingest_pdf(
        store,
        job_id,
        io.BytesIO(data),
        config=config,
        password=None if password is None else PdfPassword(password),
    )
    staged = config.workspace_root / "jobs" / job_id / "input" / f"{view.input_sha256}.pdf"
    outcome = PdfExtractionSupervisor(store, timeout=120.0).run(
        job_id,
        staged,
        key=f"extract-{run}",
        password=None if password is None else PdfPassword(password),
    )
    if outcome.job.state is not JobState.EXTRACTED:
        raise RunFailed(f"job {job_id}: text extraction failed")
    try:
        parsed = parse_job(store, job_id)
        if parsed.status != "PARSED":
            raise RunFailed("this statement layout is not supported")
    except Exception as exc:
        store.fail_job(job_id, JobReason.STAGE_ERROR, key=f"parse-{run}", actor="worker")
        raise RunFailed(f"job {job_id}: {exc}") from None
    store.advance_stage(job_id, Stage.VERIFY, key=f"verify-{run}", actor="worker")
    store.advance_stage(job_id, Stage.REVIEW_READY, key=f"ready-{run}", actor="worker")
    return job_id
