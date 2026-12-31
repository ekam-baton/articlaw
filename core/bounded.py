"""Run a cleanup step with a deadline (design T-006 section 10, T-006B).

Used only on worker shutdown and failure paths. One decision cell per call decides
between completion and abandonment; the first transition out of PENDING wins. A
wake-up is only a hint: abandonment needs the injected monotonic clock to pass the
deadline. After ABANDONED the helper thread owns the resource for good.

Two situations differ. *Refused* (``HelperNotStarted``): no helper ever ran, the
caller still owns the resource. *Abandoned*: a helper started and overran.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from typing import Generic, TypeVar

__all__ = [
    "MAX_HELPERS",
    "BoundedResult",
    "Guarded",
    "HelperNotStarted",
    "HelperRegistry",
    "HelperStartFailed",
    "Outcome",
    "RegistryClosed",
    "ResourceAbandoned",
    "ResourceNotOwned",
    "State",
    "TooManyHelpers",
    "run_bounded",
]

MAX_HELPERS = 8
_RING = 16

R = TypeVar("R")
T = TypeVar("T")
Clock = Callable[[], float]
Waiter = Callable[[threading.Event, float], object]


class HelperNotStarted(RuntimeError):
    """The step did not run; the caller keeps the resource."""


class RegistryClosed(HelperNotStarted):
    pass


class TooManyHelpers(HelperNotStarted):
    pass


class HelperStartFailed(HelperNotStarted):
    pass


class ResourceNotOwned(RuntimeError):
    """A thread used a resource that another thread owns."""


class ResourceAbandoned(ResourceNotOwned):
    """The resource stays with a helper that overran its deadline."""


class State(Enum):
    PENDING = "PENDING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    ABANDONED = "ABANDONED"
    NOT_STARTED = "NOT_STARTED"  # diagnostics only; never a cell state


class Guarded(Generic[R]):
    """A resource with exactly one owning thread at a time."""

    def __init__(self, resource: R) -> None:
        self._resource = resource
        self._owner = threading.current_thread()
        self._abandoned = False

    def use(self) -> R:
        if threading.current_thread() is not self._owner:
            if self._abandoned:
                raise ResourceAbandoned("resource was abandoned to a helper")
            raise ResourceNotOwned("resource is owned by another thread")
        return self._resource


@dataclass(frozen=True, slots=True)
class BoundedResult(Generic[T]):
    state: State
    value: T | None = None
    error: BaseException | None = None


@dataclass(frozen=True, slots=True)
class Outcome:
    """Diagnostic record: names only, never exception objects or content."""

    step: str
    state: State
    timeout: float
    error_type: str | None = None


class _Cell:
    def __init__(self) -> None:
        self.mutex = threading.Lock()
        self.done = threading.Event()
        self.state = State.PENDING
        self.value: object = None
        self.error: BaseException | None = None


class HelperRegistry:
    """Tracks helper threads until they are confirmed dead."""

    def __init__(self, cap: int = MAX_HELPERS) -> None:
        self._lock = threading.Lock()
        self._threads: dict[threading.Thread, str] = {}
        self._cap = cap
        self.closed = False
        self.leaked = False
        self.outcomes: deque[Outcome] = deque(maxlen=_RING)

    def _reap(self) -> None:
        for thread in [t for t in self._threads if not t.is_alive()]:
            del self._threads[thread]

    def reap(self) -> None:
        with self._lock:
            self._reap()

    def live(self) -> tuple[str, ...]:
        with self._lock:
            self._reap()
            return tuple(self._threads.values())

    def start(self, thread: threading.Thread, step: str) -> None:
        """Register and start in one critical section; refuse without side effects."""

        with self._lock:
            if self.closed:
                raise RegistryClosed("helper registry is closed")
            self._reap()
            if len(self._threads) >= self._cap:
                raise TooManyHelpers("too many cleanup helpers are still running")
            self._threads[thread] = step
            try:
                thread.start()
            except Exception as exc:
                del self._threads[thread]
                raise HelperStartFailed(type(exc).__name__) from None

    def close(self, timeout: float, *, clock: Clock = time.monotonic) -> tuple[str, ...]:
        """Refuse new helpers, join the rest within one deadline, return the stuck ones."""

        deadline = clock() + timeout
        with self._lock:
            self.closed = True
            self._reap()
            snapshot = list(self._threads.items())
        for thread, _step in snapshot:
            thread.join(max(0.0, deadline - clock()))
        stuck = tuple(step for thread, step in snapshot if thread.is_alive())
        self.leaked = self.leaked or bool(stuck)
        return stuck


def _wait(event: threading.Event, seconds: float) -> object:
    return event.wait(seconds)


def run_bounded(
    fn: Callable[[R], T],
    resource: Guarded[R],
    *,
    step: str,
    timeout: float,
    registry: HelperRegistry,
    clock: Clock = time.monotonic,
    wait: Waiter = _wait,
) -> BoundedResult[T]:
    """Run ``fn(resource)`` on a daemon helper and wait at most ``timeout`` seconds.

    Raises ``HelperNotStarted`` when the step could not be started at all.
    """

    if not 0 < timeout < float("inf"):
        raise ValueError("timeout must be a positive finite number")
    cell = _Cell()
    caller = threading.current_thread()
    raw = resource.use()  # only the owner may hand it over

    def helper() -> None:
        value: object = None
        error: BaseException | None = None
        try:
            value = fn(resource.use())
        except BaseException as exc:  # recorded and returned to the caller
            error = exc
        with cell.mutex:
            if cell.state is State.PENDING:
                cell.value, cell.error = value, error
                cell.state = State.COMPLETED if error is None else State.FAILED
                resource._owner = caller
        cell.done.set()

    thread = threading.Thread(target=helper, name=f"articlaw-cleanup-{step}", daemon=True)
    deadline = clock() + timeout
    resource._owner = thread
    try:
        registry.start(thread, step)
    except HelperNotStarted as exc:
        resource._owner = caller
        assert resource.use() is raw  # noqa: S101 - never handed over
        registry.outcomes.append(Outcome(step, State.NOT_STARTED, timeout, type(exc).__name__))
        raise

    while True:
        with cell.mutex:
            if cell.state is not State.PENDING:
                break
            remaining = deadline - clock()
            if remaining <= 0:
                cell.state = State.ABANDONED
                resource._abandoned = True
                break
        wait(cell.done, remaining)

    with cell.mutex:
        state = cell.state
        value = None if state is State.ABANDONED else cell.value
        error = None if state is State.ABANDONED else cell.error
    registry.reap()
    error_type = None if error is None else type(error).__name__
    registry.outcomes.append(Outcome(step, state, timeout, error_type))
    return BoundedResult(state, value, error)  # type: ignore[arg-type]
