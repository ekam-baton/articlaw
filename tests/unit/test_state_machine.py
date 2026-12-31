from __future__ import annotations

import dataclasses
import inspect
import itertools
import random
import re

import pytest

from core import state_machine as sm
from core.state_machine import (
    MAX_RETRIES,
    IdempotencyConflict,
    IllegalTransition,
    InvalidRequest,
    JobRecord,
    JobState,
    RetryLimitExceeded,
    transition,
)

S = JobState
ALL = list(JobState)
HAPPY = [S.CREATED, S.INGESTED, S.EXTRACTED, S.VERIFIED, S.NEEDS_REVIEW, S.APPROVED, S.EXPORTED]
FAILABLE = [S.CREATED, S.INGESTED, S.EXTRACTED, S.VERIFIED, S.NEEDS_REVIEW, S.APPROVED]

# Independent oracle: written by hand, NOT derived from sm.TRANSITIONS. Every other
# (from, to) pair must be rejected.
ORACLE: set[tuple[JobState, JobState]] = {
    (S.CREATED, S.INGESTED),
    (S.INGESTED, S.EXTRACTED),
    (S.EXTRACTED, S.VERIFIED),
    (S.VERIFIED, S.NEEDS_REVIEW),
    (S.NEEDS_REVIEW, S.APPROVED),
    (S.APPROVED, S.EXPORTED),
    *((s, S.FAILED) for s in FAILABLE),
    *((s, S.CANCELLED) for s in FAILABLE),
    (S.FAILED, S.CANCELLED),
    (S.NEEDS_REVIEW, S.SUPERSEDED),
    (S.APPROVED, S.SUPERSEDED),
    (S.EXPORTED, S.SUPERSEDED),
}
RETRY_ORACLE = {
    S.CREATED: S.CREATED,
    S.INGESTED: S.INGESTED,
    S.EXTRACTED: S.EXTRACTED,
    S.VERIFIED: S.VERIFIED,
    S.NEEDS_REVIEW: S.NEEDS_REVIEW,
    S.APPROVED: S.NEEDS_REVIEW,  # a failed export is re-reviewed, never silently re-approved
}


class Keys:
    """Fresh idempotency key per call."""

    def __init__(self) -> None:
        self._n = itertools.count(1)

    def __call__(self) -> str:
        return f"k{next(self._n)}"


def step(record: JobRecord, target: JobState, key: str, reason: str | None = None) -> JobRecord:
    return transition(record, target, reason, key)


def drive(record: JobRecord, states: list[JobState], keys: Keys) -> JobRecord:
    for target in states:
        record = step(record, target, keys())
    return record


def record_in(state: JobState, failed_from: JobState | None = None, retries: int = 0) -> JobRecord:
    if state is S.FAILED:
        return JobRecord(state=S.FAILED, failed_from=failed_from, reason="boom", retries=retries)
    return JobRecord(state=state, retries=retries)


# ---------------------------------------------------------------- the exhaustive matrix


def test_every_pair_matches_the_oracle_exactly() -> None:
    checked = 0
    accepted: set[tuple[JobState, JobState]] = set()
    for origin, target in itertools.product(ALL, ALL):
        origins = FAILABLE if origin is S.FAILED else [None]
        for failed_from in origins:
            record = record_in(origin, failed_from)
            reason = "needs a reason" if target is S.FAILED else None
            legal = (origin, target) in ORACLE or (
                origin is S.FAILED
                and failed_from is not None
                and (
                    target is RETRY_ORACLE[failed_from]
                    # A FAILED EXTRACTED job with no committed payload may retry
                    # from INGESTED; the job store verifies the absence of
                    # artifacts before requesting that recovery.
                    or (failed_from is S.EXTRACTED and target is S.INGESTED)
                )
            )
            checked += 1
            if legal:
                result = transition(record, target, reason, "key-1")
                assert result.state is target
                accepted.add((origin, target))
            else:
                with pytest.raises(IllegalTransition):
                    transition(record, target, reason, "key-1")
    assert checked == 90 + 10 * len(FAILABLE)  # 9 non-FAILED origins x 10 + FAILED x origins x 10
    expected = (
        ORACLE
        | {(S.FAILED, RETRY_ORACLE[f]) for f in FAILABLE}
        | {
            (S.FAILED, S.INGESTED)  # the EXTRACTED-no-payload recovery
        }
    )
    assert accepted == expected


def test_module_table_equals_the_oracle() -> None:
    table = {(a, b) for a, outs in sm.TRANSITIONS.items() for b in outs}
    assert table == ORACLE
    assert {f: sm.retry_target(f) for f in FAILABLE} == RETRY_ORACLE
    assert {S.CANCELLED, S.SUPERSEDED} == sm.TERMINAL_STATES


def test_table_is_read_only() -> None:
    with pytest.raises(TypeError):
        sm.TRANSITIONS[S.CREATED] = frozenset()  # type: ignore[index]
    assert isinstance(sm.TRANSITIONS[S.CREATED], frozenset)


# ---------------------------------------------------------------- gates and terminals


def test_approved_only_from_needs_review_and_exported_only_from_approved() -> None:
    for state in ALL:
        origins = FAILABLE if state is S.FAILED else [None]
        for failed_from in origins:
            record = record_in(state, failed_from)
            for target, only_from in ((S.APPROVED, S.NEEDS_REVIEW), (S.EXPORTED, S.APPROVED)):
                if state is only_from:
                    assert transition(record, target, None, "k").state is target
                else:
                    with pytest.raises(IllegalTransition):
                        transition(record, target, None, "k")


def test_no_shortcut_and_no_override_parameter() -> None:
    params = list(inspect.signature(transition).parameters)
    assert params == ["record", "target", "reason", "idempotency_key"]
    for hostile in ({"force": True}, {"override": True}, {"skip_review": True}):
        with pytest.raises(TypeError):
            transition(JobRecord(), S.APPROVED, None, "k", **hostile)  # type: ignore[call-arg]
    # even a long chain of failures and retries never reaches APPROVED without NEEDS_REVIEW
    keys = Keys()
    record = drive(JobRecord(), [S.INGESTED, S.EXTRACTED, S.VERIFIED], keys)
    with pytest.raises(IllegalTransition):
        step(record, S.APPROVED, keys())
    failed = step(record, S.FAILED, keys(), "x")
    with pytest.raises(IllegalTransition):
        step(failed, S.APPROVED, keys())


@pytest.mark.parametrize("terminal", [S.CANCELLED, S.SUPERSEDED])
def test_terminal_states_have_no_outgoing_transitions(terminal: JobState) -> None:
    record = record_in(terminal)
    assert record.is_terminal
    for target in ALL:
        with pytest.raises(IllegalTransition):
            transition(record, target, "r" if target is S.FAILED else None, "k")


def test_exported_can_only_be_superseded() -> None:
    record = record_in(S.EXPORTED)
    assert not record.is_terminal
    assert transition(record, S.SUPERSEDED, None, "k").state is S.SUPERSEDED


# ---------------------------------------------------------------- reasons


@pytest.mark.parametrize(
    "bad", [None, "", " ", " padded", "padded ", "two\nlines", "tab\t", "x" * 201, "\x00"]
)
def test_failed_requires_a_valid_reason(bad: str | None) -> None:
    with pytest.raises(InvalidRequest):
        transition(JobRecord(), S.FAILED, bad, "k")


def test_reason_boundaries_and_types() -> None:
    assert transition(JobRecord(), S.FAILED, "x" * 200, "k").reason == "x" * 200
    assert transition(JobRecord(), S.FAILED, "unicode ok: विफल", "k").state is S.FAILED
    for bad in (123, b"x", ["x"]):
        with pytest.raises(InvalidRequest):
            transition(JobRecord(), S.FAILED, bad, "k")  # type: ignore[arg-type]
    with pytest.raises(InvalidRequest):  # an invalid optional reason is refused too
        transition(JobRecord(), S.INGESTED, "bad\nreason", "k")


# ---------------------------------------------------------------- retries and interruptions


def test_retries_are_bounded_and_counted() -> None:
    keys = Keys()
    record = JobRecord()
    for attempt in range(1, MAX_RETRIES + 1):
        record = step(record, S.FAILED, keys(), "interrupted")
        assert record.failed_from is S.CREATED and record.retries == attempt - 1
        record = step(record, S.CREATED, keys())
        assert record.retries == attempt and record.state is S.CREATED
    failed = step(record, S.FAILED, keys(), "interrupted")  # failing is always allowed
    with pytest.raises(RetryLimitExceeded):
        step(failed, S.CREATED, keys())
    assert failed.retries == MAX_RETRIES
    assert step(failed, S.CANCELLED, keys(), "retries exhausted").state is S.CANCELLED


def test_retry_goes_back_to_the_failed_state_with_extract_recovery() -> None:
    keys = Keys()
    record = drive(JobRecord(), [S.INGESTED, S.EXTRACTED], keys)
    failed = step(record, S.FAILED, keys(), "worker died")
    assert failed.failed_from is S.EXTRACTED
    # A FAILED EXTRACTED job with no committed payload may recover from INGESTED;
    # the job store is responsible for checking that no payload/pages exist.
    for wrong in (S.CREATED, S.VERIFIED, S.NEEDS_REVIEW, S.FAILED, S.EXPORTED):
        with pytest.raises(IllegalTransition):
            step(failed, wrong, keys(), "again" if wrong is S.FAILED else None)
    resumed = step(failed, S.EXTRACTED, keys())
    assert resumed.state is S.EXTRACTED and resumed.failed_from is None
    recovered = step(failed, S.INGESTED, keys())
    assert recovered.state is S.INGESTED and recovered.failed_from is None


def test_failed_export_must_be_re_reviewed() -> None:
    keys = Keys()
    record = drive(JobRecord(), HAPPY[1:6], keys)  # ... NEEDS_REVIEW, APPROVED
    assert record.state is S.APPROVED
    failed = step(record, S.FAILED, keys(), "disk full")
    with pytest.raises(IllegalTransition):
        step(failed, S.APPROVED, keys())
    with pytest.raises(IllegalTransition):
        step(failed, S.EXPORTED, keys())
    back = step(failed, S.NEEDS_REVIEW, keys())
    assert drive(back, [S.APPROVED, S.EXPORTED], keys).state is S.EXPORTED


@pytest.mark.parametrize("fail_at", FAILABLE)
def test_interrupted_job_resumes_or_fails_clearly_from_every_state(fail_at: JobState) -> None:
    keys = Keys()
    path = HAPPY[1 : HAPPY.index(fail_at) + 1]
    record = drive(JobRecord(), path, keys)
    assert record.state is fail_at
    failed = step(record, S.FAILED, keys(), "interrupted")
    assert failed.reason == "interrupted" and failed.failed_from is fail_at
    resumed = step(failed, sm.retry_target(fail_at), keys())
    assert resumed.retries == 1
    remaining = HAPPY[HAPPY.index(resumed.state) + 1 :]
    assert drive(resumed, remaining, keys).state is S.EXPORTED
    # or it is abandoned instead, which is just as explicit
    assert step(failed, S.CANCELLED, keys(), "abandoned").state is S.CANCELLED


def test_cancel_and_supersede_paths() -> None:
    keys = Keys()
    mid = drive(JobRecord(), [S.INGESTED, S.EXTRACTED], keys)
    assert step(mid, S.CANCELLED, keys()).is_terminal
    exported = drive(JobRecord(), HAPPY[1:], keys)
    assert step(exported, S.SUPERSEDED, keys(), "replaced by corrected job").is_terminal
    with pytest.raises(IllegalTransition):
        step(exported, S.CANCELLED, keys())  # an exported job is superseded, not cancelled


# ---------------------------------------------------------------- idempotency


def test_replay_with_same_key_is_a_no_op_and_counts_nothing_twice() -> None:
    keys = Keys()
    failed = step(drive(JobRecord(), [S.INGESTED], keys), S.FAILED, "key-fail", "boom")
    assert transition(failed, S.FAILED, "boom", "key-fail") == failed
    retried = step(failed, S.INGESTED, "key-retry")
    assert retried.retries == 1
    assert transition(retried, S.INGESTED, None, "key-retry") is retried
    assert transition(retried, S.INGESTED, None, "key-retry").retries == 1


def test_same_key_for_a_different_request_is_a_conflict() -> None:
    record = step(JobRecord(), S.INGESTED, "key-a")
    for target in (S.EXTRACTED, S.CANCELLED, S.CREATED, S.APPROVED):
        with pytest.raises(IdempotencyConflict):
            transition(record, target, None, "key-a")
    with pytest.raises(IdempotencyConflict):  # same target, different reason
        transition(record, S.INGESTED, "different reason", "key-a")


def test_same_request_with_a_different_key_is_not_idempotent() -> None:
    record = step(JobRecord(), S.INGESTED, "key-a")
    with pytest.raises(IllegalTransition):
        transition(record, S.INGESTED, None, "key-b")


def test_only_the_latest_key_is_remembered_documented_limit() -> None:
    # Durable de-duplication of older keys is the job store's job (T-006).
    record = step(step(JobRecord(), S.INGESTED, "key-a"), S.EXTRACTED, "key-b")
    assert transition(record, S.VERIFIED, None, "key-a").state is S.VERIFIED


@pytest.mark.parametrize(
    "bad", ["", " ", "a b", "a/b", "-leading", "x" * 129, "k\n", "ключ", None, 7]
)
def test_idempotency_key_validation(bad: object) -> None:
    with pytest.raises(InvalidRequest):
        transition(JobRecord(), S.INGESTED, None, bad)  # type: ignore[arg-type]


def test_key_boundaries() -> None:
    assert transition(JobRecord(), S.INGESTED, None, "a" * 128).last_key == "a" * 128
    assert transition(JobRecord(), S.INGESTED, None, "Job_42.step:3-x").state is S.INGESTED


# ---------------------------------------------------------------- records and request validation


def test_records_are_immutable_and_transitions_do_not_mutate() -> None:
    record = JobRecord()
    with pytest.raises(dataclasses.FrozenInstanceError):
        record.state = S.APPROVED  # type: ignore[misc]
    after = transition(record, S.INGESTED, None, "k")
    assert record == JobRecord() and after is not record


@pytest.mark.parametrize(
    "kwargs",
    [
        {"state": S.FAILED},  # no origin, no reason
        {"state": S.FAILED, "failed_from": S.CREATED},  # no reason
        {"state": S.FAILED, "failed_from": S.FAILED, "reason": "r"},
        {"state": S.FAILED, "failed_from": S.EXPORTED, "reason": "r"},
        {"state": S.FAILED, "failed_from": S.CANCELLED, "reason": "r"},
        {"state": S.CREATED, "failed_from": S.CREATED},
        {"retries": -1},
        {"retries": MAX_RETRIES + 1},
        {"retries": True},
        {"state": "CREATED"},
        {"reason": "bad\nreason"},
        {"last_key": "bad key"},
    ],
)
def test_impossible_records_are_refused(kwargs: dict[str, object]) -> None:
    with pytest.raises(InvalidRequest):
        JobRecord(**kwargs)  # type: ignore[arg-type]


def test_bad_arguments_are_refused() -> None:
    with pytest.raises(InvalidRequest):
        transition(None, S.INGESTED, None, "k")  # type: ignore[arg-type]
    for bad_target in ("INGESTED", None, 1):
        with pytest.raises(InvalidRequest):
            transition(JobRecord(), bad_target, None, "k")  # type: ignore[arg-type]
    with pytest.raises(InvalidRequest):
        sm.retry_target(S.EXPORTED)


def test_errors_never_echo_reason_or_key() -> None:
    marker = "CLIENT-NAME-MARKER"
    cases = [
        lambda: transition(JobRecord(), S.APPROVED, marker, "key-" + marker),
        lambda: transition(JobRecord(), S.FAILED, marker + "\n", "k"),
        lambda: transition(JobRecord(), S.INGESTED, None, "bad key " + marker),
        lambda: transition(step(JobRecord(), S.INGESTED, "k1"), S.CANCELLED, marker, "k1"),
    ]
    for call in cases:
        with pytest.raises(sm.StateMachineError) as info:
            call()
        assert marker not in str(info.value)


# ---------------------------------------------------------------- invariants under random walks


def test_random_walks_never_break_invariants() -> None:
    rng = random.Random(20261213)
    for _ in range(300):
        record = JobRecord()
        history = [S.CREATED]
        for n in range(200):
            target = rng.choice(ALL)
            reason = "random failure" if target is S.FAILED or rng.random() < 0.2 else None
            before = record
            try:
                record = transition(before, target, reason, f"walk-{n}")
            except IllegalTransition:
                assert record is before
                continue
            history.append(record.state)
            assert 0 <= record.retries <= MAX_RETRIES
            if record.state is S.APPROVED:
                assert history[-2] is S.NEEDS_REVIEW  # approval only straight after review
            if record.state is S.EXPORTED:
                assert history[-2] is S.APPROVED
            if before.is_terminal:
                raise AssertionError("left a terminal state")
            if record.state is S.FAILED:
                assert record.reason and record.failed_from is before.state
    # the walk reached every state at least once across the run is not required; invariants are


# ---------------------------------------------------------------- docstring vs code


def _doc_blocks() -> tuple[dict[JobState, set[str]], dict[str, str]]:
    doc = sm.__doc__ or ""
    table: dict[JobState, set[str]] = {}
    for match in re.finditer(r"^    ([A-Z_]+)\s+->\s+(.+)$", doc, re.MULTILINE):
        table[JobState[match[1]]] = {t.strip() for t in match[2].split(",")}
    retries: dict[str, str] = {}
    for match in re.finditer(r"^    retry from (.+?) -> (.+)$", doc, re.MULTILINE):
        retries[match[1]] = match[2]
    return table, retries


def test_docstring_table_matches_code() -> None:
    table, _ = _doc_blocks()
    assert set(table) == set(ALL)  # one line per state
    for state in ALL:
        words = table[state]
        if not sm.TRANSITIONS[state] and state is not S.FAILED:
            assert words == {"(terminal)"}
            continue
        expected = {s.value for s in sm.TRANSITIONS[state]}
        if state is S.FAILED:
            assert words == expected | {"RETRY"}
        else:
            assert words == expected


def test_docstring_retry_rules_match_code() -> None:
    _, retries = _doc_blocks()
    assert retries["CREATED, INGESTED, EXTRACTED, VERIFIED, NEEDS_REVIEW"] == "the same state"
    assert retries["APPROVED"].startswith("NEEDS_REVIEW")
    for state in (S.CREATED, S.INGESTED, S.EXTRACTED, S.VERIFIED, S.NEEDS_REVIEW):
        assert sm.retry_target(state) is state
    assert sm.retry_target(S.APPROVED) is S.NEEDS_REVIEW
    assert "MAX_RETRIES" in (sm.__doc__ or "")


def test_module_is_pure_stdlib() -> None:
    source = inspect.getsource(sm)
    for banned in (
        "import os",
        "import sys",
        "import time",
        "import logging",
        "open(",
        "subprocess",
    ):
        assert banned not in source
