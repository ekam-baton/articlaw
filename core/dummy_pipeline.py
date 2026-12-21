"""Synchronous dummy pipeline over the job store (T-006A). No threads, no worker, no document.

It exists to prove the foundation end to end before any real parsing: it advances a job through
the worker stages (ingest, extract, verify, review_ready) and, only for an APPROVED job, export.
It stops at NEEDS_REVIEW and never approves: there is no production approval path (T-014), and
tests approve through ``tests/support/simulated_human.py``.

Idempotency keys derive from the persisted transition count, so re-running after a crash reuses
the same key for the same step and the store replays it instead of repeating the stage. A stage
that raises is recorded as FAILED with the fixed reason ``stage_error`` (never the exception text)
and ``StageFailure`` is raised; the next run retries within the T-003 retry budget.

CALLBACK CONTRACT (read before passing ``prepare_stage``)
---------------------------------------------------------
``prepare_stage`` is a PRE-COMMIT hook for side-effect-free preparation or validation only (for
example: check that an input is well formed, compute something in memory). It runs BEFORE the
stage's transition commits, so:

* it may run more than once for the same stage (a crash, a failed COMMIT, a retry after FAILED, or
  a re-run all repeat it), and it may run for a stage whose transition then never commits (the
  writer re-validates under the write lock and can refuse);
* it must not publish, export, write files outside scratch space, call the network, send anything,
  or perform any irreversible or externally visible action;
* it is never called for ``Stage.EXPORT``: export has no hook here at all. T-006A exports nothing.

T-006A guarantees: every state transition commits at most once (idempotency keys derive from the
persisted transition count), is audit-first, and forged or corrupted state never reaches the
callback. T-006A does NOT guarantee that the callback runs exactly once, and offers no post-commit
hook. A durable post-commit side-effect mechanism (an outbox: record the intent in the same
transaction as the transition, run the effect afterwards, make it idempotent) is a separate task
that must be scoped by the owner before any real export, publication or network work.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Final

from core.job_store import JobReason, JobStore, JobView, Stage
from core.state_machine import JobState

__all__ = ["PREPARE_STAGES", "StageFailure", "run_pipeline"]

_NEXT_STAGE: Final = {
    JobState.CREATED: Stage.INGEST,
    JobState.INGESTED: Stage.EXTRACT,
    JobState.EXTRACTED: Stage.VERIFY,
    JobState.VERIFIED: Stage.REVIEW_READY,
    JobState.APPROVED: Stage.EXPORT,
}
# Stages that accept a side-effect-free preparation callback. EXPORT is deliberately absent.
PREPARE_STAGES: Final = frozenset({Stage.INGEST, Stage.EXTRACT, Stage.VERIFY, Stage.REVIEW_READY})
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
    prepare_stage: Callable[[Stage], None] | None = None,
) -> JobView:
    """Advance ``job_id`` until it needs review, is exported, or is cancelled or superseded.

    ``prepare_stage`` is a pre-commit, side-effect-free preparation hook (see the module's
    callback contract): it may repeat, it is never called for EXPORT, and it must not do anything
    externally visible. If it raises, the job is failed with ``stage_error``. Re-running resumes
    from the persisted state.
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
            if prepare_stage is not None and stage in PREPARE_STAGES:
                prepare_stage(stage)
        except Exception:
            store.fail_job(
                job_id,
                JobReason.STAGE_ERROR,
                key=f"pipe-{job_id}-{view.transitions + 1}-fail",
                actor=actor,
            )
            raise StageFailure("stage failed") from None
        store.advance_stage(job_id, stage, key=f"pipe-{job_id}-{view.transitions + 1}", actor=actor)
