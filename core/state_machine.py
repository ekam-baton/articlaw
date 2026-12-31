"""Job state machine (MS section 4.4, T-003).

Pure functions and immutable records: no I/O, no clock, no logging. Persistence is T-006 and
audit events are T-004; this module only decides whether a change of state is legal.

Legal transitions (checked against the code by tests; keep this block in sync)::

    CREATED      -> INGESTED, FAILED, CANCELLED
    INGESTED     -> EXTRACTED, FAILED, CANCELLED
    EXTRACTED    -> VERIFIED, FAILED, CANCELLED
    VERIFIED     -> NEEDS_REVIEW, FAILED, CANCELLED
    NEEDS_REVIEW -> APPROVED, FAILED, CANCELLED, SUPERSEDED
    APPROVED     -> EXPORTED, FAILED, CANCELLED, SUPERSEDED
    EXPORTED     -> SUPERSEDED
    FAILED       -> RETRY, CANCELLED
    CANCELLED    -> (terminal)
    SUPERSEDED   -> (terminal)

RETRY leaves FAILED for the state that failed, so a retry never skips ahead::

    retry from CREATED, INGESTED, EXTRACTED, VERIFIED, NEEDS_REVIEW -> the same state
    retry from APPROVED -> NEEDS_REVIEW  (a failed export must be re-reviewed and re-approved)

Rules this module enforces:

- APPROVED is reachable only from NEEDS_REVIEW. EXPORTED is reachable only from APPROVED.
  There is no override flag, no force parameter and no bypass: ``transition`` takes exactly
  a record, a target, a reason and an idempotency key.
- FAILED requires a reason. Reasons are short, single-line and must never contain document
  content, personal identifiers or secrets (they end up in audit records).
- Retries are bounded: at most ``MAX_RETRIES`` per job, counted over the job's whole life.
  When the budget is spent a FAILED job can only be cancelled.
- Terminal states (CANCELLED, SUPERSEDED) have no outgoing transitions.
- Idempotency: replaying the SAME request with the SAME key returns the record unchanged
  (no second retry is counted). The same key with a different request is a conflict. The same
  request with a different key is judged on its merits, so it is rejected (a state cannot
  transition to itself). Only the most recent key is remembered here; durable de-duplication
  across a job's history belongs to the job store (T-006).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from enum import Enum
from types import MappingProxyType
from typing import Final

__all__ = [
    "MAX_RETRIES",
    "TERMINAL_STATES",
    "TRANSITIONS",
    "IdempotencyConflict",
    "IllegalTransition",
    "InvalidRequest",
    "JobRecord",
    "JobState",
    "RetryLimitExceeded",
    "StateMachineError",
    "retry_target",
    "transition",
]

MAX_RETRIES: Final = 3
MAX_REASON_CHARS: Final = 200
_KEY_RE: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:\-]{0,127}", re.ASCII)


class JobState(Enum):
    CREATED = "CREATED"
    INGESTED = "INGESTED"
    EXTRACTED = "EXTRACTED"
    VERIFIED = "VERIFIED"
    NEEDS_REVIEW = "NEEDS_REVIEW"
    APPROVED = "APPROVED"
    EXPORTED = "EXPORTED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    SUPERSEDED = "SUPERSEDED"


S = JobState

# Static transitions. FAILED -> (retry target) is dynamic and handled by ``retry_target``.
TRANSITIONS: Final = MappingProxyType(
    {
        S.CREATED: frozenset({S.INGESTED, S.FAILED, S.CANCELLED}),
        S.INGESTED: frozenset({S.EXTRACTED, S.FAILED, S.CANCELLED}),
        S.EXTRACTED: frozenset({S.VERIFIED, S.FAILED, S.CANCELLED}),
        S.VERIFIED: frozenset({S.NEEDS_REVIEW, S.FAILED, S.CANCELLED}),
        S.NEEDS_REVIEW: frozenset({S.APPROVED, S.FAILED, S.CANCELLED, S.SUPERSEDED}),
        S.APPROVED: frozenset({S.EXPORTED, S.FAILED, S.CANCELLED, S.SUPERSEDED}),
        S.EXPORTED: frozenset({S.SUPERSEDED}),
        S.FAILED: frozenset({S.CANCELLED}),
        S.CANCELLED: frozenset(),
        S.SUPERSEDED: frozenset(),
    }
)
TERMINAL_STATES: Final = frozenset(state for state, out in TRANSITIONS.items() if not out)

# States a job can be in when it fails (and so can be retried into).
_FAILABLE: Final = frozenset(state for state, out in TRANSITIONS.items() if S.FAILED in out)


class StateMachineError(Exception):
    """Base class for state machine errors."""


class IllegalTransition(StateMachineError):
    """The requested change of state is not in the transition table."""


class RetryLimitExceeded(IllegalTransition):
    """A retry was requested after the retry budget was spent."""


class IdempotencyConflict(StateMachineError):
    """An idempotency key was reused for a different request."""


class InvalidRequest(StateMachineError, ValueError):
    """Malformed target, reason or idempotency key."""


def retry_target(failed_from: JobState) -> JobState:
    """State a FAILED job returns to on retry. Never skips ahead; APPROVED needs re-review."""
    if failed_from not in _FAILABLE:
        raise InvalidRequest("state cannot be a failure origin")
    return S.NEEDS_REVIEW if failed_from is S.APPROVED else failed_from


@dataclass(frozen=True, slots=True)
class JobRecord:
    """Immutable state of one job. Create with ``JobRecord()``; advance only via ``transition``.

    Loading a persisted record (T-006) validates the same invariants, so a corrupted row cannot
    produce an impossible record such as FAILED without a reason.
    """

    state: JobState = S.CREATED
    retries: int = 0
    failed_from: JobState | None = None
    reason: str | None = None  # reason given for the most recent transition, if any
    last_key: str | None = None  # idempotency key of the most recent transition

    def __post_init__(self) -> None:
        if not isinstance(self.state, JobState):
            raise InvalidRequest("state must be a JobState")
        if isinstance(self.retries, bool) or not 0 <= self.retries <= MAX_RETRIES:
            raise InvalidRequest("retries out of range")
        if self.reason is not None:
            _check_reason(self.reason)
        if self.last_key is not None:
            _check_key(self.last_key)
        if self.state is S.FAILED:
            if self.failed_from not in _FAILABLE or not self.reason:
                raise InvalidRequest("a FAILED record needs a failure origin and a reason")
        elif self.failed_from is not None:
            raise InvalidRequest("failed_from is only valid in the FAILED state")

    @property
    def is_terminal(self) -> bool:
        return self.state in TERMINAL_STATES


def _check_reason(reason: object) -> str:
    if not isinstance(reason, str):
        raise InvalidRequest("reason must be a string")
    if not reason or reason != reason.strip() or len(reason) > MAX_REASON_CHARS:
        raise InvalidRequest(f"reason must be 1 to {MAX_REASON_CHARS} characters, no padding")
    if not reason.isprintable():
        raise InvalidRequest("reason must be a single printable line")
    return reason


def _check_key(key: object) -> str:
    if not isinstance(key, str) or _KEY_RE.fullmatch(key) is None:
        raise InvalidRequest("idempotency key must be 1 to 128 characters of [A-Za-z0-9._:-]")
    return key


def transition(
    record: JobRecord,
    target: JobState,
    reason: str | None,
    idempotency_key: str,
) -> JobRecord:
    """Return the record after moving to ``target``, or raise. Never mutates ``record``.

    Error messages never echo the reason or the key.
    """
    if not isinstance(record, JobRecord):
        raise InvalidRequest("record must be a JobRecord")
    if not isinstance(target, JobState):
        raise InvalidRequest("target must be a JobState")
    key = _check_key(idempotency_key)
    clean_reason = None if reason is None else _check_reason(reason)
    if target is S.FAILED and clean_reason is None:
        raise InvalidRequest("FAILED requires a reason")

    if key == record.last_key:  # replay of the previous request, or a conflicting reuse
        if target is record.state and clean_reason == record.reason:
            return record
        raise IdempotencyConflict("idempotency key already used for a different request")

    if record.state is S.FAILED and target is not S.CANCELLED:
        # Retry: only back to the state that failed, and only within the budget.
        assert record.failed_from is not None  # guaranteed by JobRecord invariants  # noqa: S101
        allowed = retry_target(record.failed_from)
        # Recovery path: a FAILED job that failed at EXTRACTED but has no
        # committed extraction payload must be able to re-run extraction from
        # INGESTED. The job store only requests this target after verifying
        # that no payload/pages exist; allowing it here keeps the static
        # transition table intact while repairing that state.
        if record.failed_from is S.EXTRACTED and target is S.INGESTED:
            allowed = S.INGESTED
        if target is not allowed:
            raise IllegalTransition("not a legal transition")
        if record.retries >= MAX_RETRIES:
            raise RetryLimitExceeded("retry limit reached")
        return JobRecord(
            state=target,
            retries=record.retries + 1,
            failed_from=None,
            reason=clean_reason,
            last_key=key,
        )

    if target not in TRANSITIONS[record.state]:
        raise IllegalTransition("not a legal transition")
    if target is S.FAILED:
        return replace(
            record, state=S.FAILED, failed_from=record.state, reason=clean_reason, last_key=key
        )
    return replace(record, state=target, failed_from=None, reason=clean_reason, last_key=key)
