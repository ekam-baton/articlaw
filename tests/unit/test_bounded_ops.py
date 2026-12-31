"""T-006B bounded cleanup: deterministic races, refusals and teardown."""

from __future__ import annotations

import threading

import pytest

from core.bounded import (
    Guarded,
    HelperRegistry,
    HelperStartFailed,
    RegistryClosed,
    ResourceAbandoned,
    ResourceNotOwned,
    State,
    TooManyHelpers,
    run_bounded,
)

LIMIT = 5.0  # real-time safety bound for every barrier


class Timeline:
    """A clock that moves only when a test says the wait timed out."""

    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now

    def timeout(self, _event: threading.Event, seconds: float) -> None:
        self.now += seconds


def _hold() -> tuple[threading.Event, threading.Event]:
    return threading.Event(), threading.Event()


def _join(registry: HelperRegistry) -> None:
    assert registry.close(LIMIT) == ()


def test_completed_step_returns_its_value_and_the_resource() -> None:
    registry, resource = HelperRegistry(), Guarded([1])
    result = run_bounded(len, resource, step="count", timeout=LIMIT, registry=registry)
    assert (result.state, result.value) == (State.COMPLETED, 1)
    assert resource.use() == [1]
    _join(registry)


def test_failed_step_returns_the_error() -> None:
    def boom(_: object) -> None:
        raise KeyError("synthetic")

    registry, resource = HelperRegistry(), Guarded(1)
    result = run_bounded(boom, resource, step="boom", timeout=LIMIT, registry=registry)
    assert result.state is State.FAILED and isinstance(result.error, KeyError)
    assert resource.use() == 1
    assert registry.outcomes[-1].error_type == "KeyError"


def test_overrun_is_abandoned_and_the_helper_keeps_the_resource() -> None:
    entered, release = _hold()
    seen: list[object] = []

    def stuck(value: object) -> str:
        entered.set()
        release.wait(LIMIT)
        seen.append(value)
        return "late"

    clock = Timeline()

    def expire(event: threading.Event, seconds: float) -> None:
        assert entered.wait(LIMIT)
        clock.timeout(event, seconds)

    registry, resource = HelperRegistry(), Guarded("conn")
    result = run_bounded(
        stuck, resource, step="s", timeout=5, registry=registry, clock=clock, wait=expire
    )
    assert (result.state, result.value) == (State.ABANDONED, None)
    with pytest.raises(ResourceAbandoned):
        resource.use()
    release.set()
    _join(registry)
    assert seen == ["conn"]  # ran once, never retried
    with pytest.raises(ResourceAbandoned):
        resource.use()  # a late completion does not give it back


def test_completion_beats_a_waiter_that_claims_a_timeout() -> None:
    clock = Timeline()

    def lie(event: threading.Event, seconds: float) -> None:
        assert event.wait(LIMIT)  # the helper has recorded its result
        clock.timeout(event, seconds)

    registry, resource = HelperRegistry(), Guarded(1)
    result = run_bounded(
        str, resource, step="s", timeout=5, registry=registry, clock=clock, wait=lie
    )
    assert (result.state, result.value) == (State.COMPLETED, "1")


def test_early_wake_ups_never_abandon() -> None:
    release = threading.Event()
    wakes: list[float] = []

    def spurious(event: threading.Event, seconds: float) -> None:
        wakes.append(seconds)
        if len(wakes) == 3:
            release.set()
            assert event.wait(LIMIT)

    registry, resource = HelperRegistry(), Guarded(1)
    result = run_bounded(
        lambda _: release.wait(LIMIT),
        resource,
        step="s",
        timeout=5,
        registry=registry,
        clock=Timeline(),
        wait=spurious,
    )
    assert result.state is State.COMPLETED and wakes == [5, 5, 5]


def test_caller_cannot_use_the_resource_while_the_helper_has_it() -> None:
    release = threading.Event()
    registry, resource = HelperRegistry(), Guarded(1)

    def check(event: threading.Event, _seconds: float) -> None:
        with pytest.raises(ResourceNotOwned):
            resource.use()
        release.set()
        assert event.wait(LIMIT)

    run_bounded(
        lambda _: release.wait(LIMIT),
        resource,
        step="s",
        timeout=5,
        registry=registry,
        wait=check,
    )
    assert resource.use() == 1


def _refused(registry: HelperRegistry, error: type[Exception]) -> None:
    calls: list[object] = []
    resource = Guarded("conn")
    before = threading.active_count()
    with pytest.raises(error):
        run_bounded(calls.append, resource, step="s", timeout=5, registry=registry)
    assert calls == [] and resource.use() == "conn"
    assert threading.active_count() == before
    assert registry.outcomes[-1].state is State.NOT_STARTED


def test_closed_registry_refuses() -> None:
    registry = HelperRegistry()
    _join(registry)
    _refused(registry, RegistryClosed)


def test_cap_refuses() -> None:
    _refused(HelperRegistry(cap=0), TooManyHelpers)


def test_thread_start_failure_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(_: threading.Thread) -> None:
        raise OSError("synthetic")

    registry = HelperRegistry()
    monkeypatch.setattr(threading.Thread, "start", fail)
    _refused(registry, HelperStartFailed)
    assert registry.live() == ()


def test_stuck_helper_stays_visible_and_is_reported_as_leaked() -> None:
    release = threading.Event()
    clock = Timeline()
    registry = HelperRegistry(cap=1)
    run_bounded(
        lambda _: release.wait(LIMIT),
        Guarded(1),
        step="stuck",
        timeout=5,
        registry=registry,
        clock=clock,
        wait=clock.timeout,
    )
    assert registry.live() == ("stuck",)
    _refused(registry, TooManyHelpers)
    assert registry.close(0.01) == ("stuck",) and registry.leaked
    release.set()
    assert registry.close(LIMIT) == ()


def test_finished_helpers_do_not_pile_up_and_the_ring_is_bounded() -> None:
    registry = HelperRegistry(cap=2)
    for _ in range(40):
        run_bounded(str, Guarded(1), step="s", timeout=LIMIT, registry=registry)
    _join(registry)
    assert registry.live() == () and len(registry.outcomes) == 16


@pytest.mark.parametrize("timeout", [0, -1, float("inf"), float("nan")])
def test_timeout_must_be_positive_and_finite(timeout: float) -> None:
    with pytest.raises(ValueError, match="timeout"):
        run_bounded(str, Guarded(1), step="s", timeout=timeout, registry=HelperRegistry())
