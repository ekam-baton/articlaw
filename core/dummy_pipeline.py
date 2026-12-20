"""Synchronous dummy pipeline over the job store (T-006A). No threads, no worker, no document.

It exists to prove the foundation end to end before any real parsing: it advances a job through
the worker stages (ingest, extract, verify, review_ready) and, only for an APPROVED job, export.
It stops at NEEDS_REVIEW and never approves: there is no production approval path (T-014), and
tests approve through ``tests/support/simulated_human.py``.

Idempotency keys derive from the persisted transition count, so re-running after a crash reuses
the same key for the same step and the store replays it instead of repeating the stage. A stage
that raises is recorded as FAILED with the fixed reason ``stage_error`` (never the exception text)
and ``StageFailure`` is raised; the next run retries within the T-003 retry budget.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Final

from core.job_store import JobReason, JobStore, JobView, Stage
from core.state_machine import JobState

__all__ = ["StageFailure", "run_pipeline"]

_NEXT_STAGE: Final = {
    JobState.CREATED: Stage.INGEST,
    JobState.INGESTED: Stage.EXTRACT,
    JobState.EXTRACTED: Stage.VERIFY,
    JobState.VERIFIED: Stage.REVIEW_READY,
    JobState.APPROVED: Stage.EXPORT,
}
_STOP_STATES: Final = frozenset(
    {JobState.NEEDS_REVIEW, JobState.EXPORTED, JobState.CANCELLED, JobState.SUPERSEDED}
)


class StageFailure(Exception):
    """A stage raised; the job was moved to FAILED. The original error text is not kept."""


def run_pipeline(
    store: JobStore,
    job_id: str,
    *,
    actor: str = "worker",
    before_stage: Callable[[Stage], None] | None = None,
) -> JobView:
    """Advance ``job_id`` until it needs review, is exported, or is cancelled or superseded.

    ``before_stage`` runs before each stage commits (the stage's work); if it raises, the job is
    failed with ``stage_error``. Re-running resumes from the persisted state.
    """
    while True:
        view = store.get_job(job_id)
        if view.state in _STOP_STATES:
            return view
        if view.state is JobState.FAILED:
            store.retry_job(job_id, key=f"pipe-{job_id}-{view.transitions + 1}-retry", actor=actor)
            continue
        stage = _NEXT_STAGE.get(view.state)
        if stage is None:
            return view
        try:
            if before_stage is not None:
                before_stage(stage)
        except Exception:
            store.fail_job(
                job_id,
                JobReason.STAGE_ERROR,
                key=f"pipe-{job_id}-{view.transitions + 1}-fail",
                actor=actor,
            )
            raise StageFailure("stage failed") from None
        store.advance_stage(job_id, stage, key=f"pipe-{job_id}-{view.transitions + 1}", actor=actor)
