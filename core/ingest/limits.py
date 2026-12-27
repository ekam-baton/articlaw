"""Limits and configuration (T-008). Every number is a proposal, not a measurement (OD-1)."""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

from core.ingest.errors import InvalidIngestConfig

__all__ = ["IngestConfig", "IngestLimits", "InboxPolicy"]

MIB: Final = 1024 * 1024
GIB: Final = 1024 * MIB

_CEILINGS: Final = {
    "max_bytes": 250 * MIB,
    "max_pages": 1000,
    "max_objects": 200_000,
    "max_depth": 32,
    "probe_timeout_s": 20.0,
    "probe_memory_bytes": 512 * MIB,
}
INBOX_MAX_TOTAL_BYTES_CEILING: Final = 20 * GIB
INBOX_MAX_PENDING_CEILING: Final = 1000


def _positive(value: object, ceiling: float | None, *, integer: bool = True) -> None:
    kinds: tuple[type, ...] = (int,) if integer else (int, float)
    if type(value) not in kinds:
        raise InvalidIngestConfig("a limit has the wrong type")
    number = float(value)  # type: ignore[arg-type]
    if not number > 0 or (ceiling is not None and number > ceiling):
        raise InvalidIngestConfig("a limit is out of range")


@dataclass(frozen=True, slots=True)
class IngestLimits:
    """Values may be lowered, never raised above the ceilings. ``probe_memory_bytes`` is applied
    on Linux only. See the design record, Q2 table, for what is enforced and what is not."""

    max_bytes: int = 100 * MIB
    max_pages: int = 300
    max_objects: int = 200_000
    max_depth: int = 32
    probe_timeout_s: float = 20.0
    probe_memory_bytes: int = 512 * MIB

    def __post_init__(self) -> None:
        for name, ceiling in _CEILINGS.items():
            _positive(getattr(self, name), ceiling, integer=name != "probe_timeout_s")


@dataclass(frozen=True, slots=True)
class InboxPolicy:
    """Owner-chosen values, no defaults. Aggregate limits are best-effort admission control, not a
    strict storage bound. Age thresholds only label entries; nothing is deleted by age."""

    max_total_bytes: int
    max_pending: int
    abandoned_after_s: int
    partial_after_s: int
    on_full: str = "REJECT_NEW"

    def __post_init__(self) -> None:
        _positive(self.max_total_bytes, INBOX_MAX_TOTAL_BYTES_CEILING)
        _positive(self.max_pending, INBOX_MAX_PENDING_CEILING)
        _positive(self.abandoned_after_s, None)
        _positive(self.partial_after_s, None)
        if self.on_full != "REJECT_NEW":
            raise InvalidIngestConfig("the only supported behaviour is REJECT_NEW")


def _is_reparse_point(info: os.stat_result) -> bool:
    attributes = getattr(info, "st_file_attributes", 0)
    return bool(attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


@dataclass(frozen=True, slots=True)
class IngestConfig:
    """``workspace_root`` is trusted configuration, validated once here; it must be the same
    directory given to ``JobStore``. It is never created."""

    workspace_root: Path
    inbox: InboxPolicy
    limits: IngestLimits = field(default_factory=IngestLimits)
    max_root_length: int = 150  # leaves room for the layout within Windows path limits

    def __post_init__(self) -> None:
        if not isinstance(self.inbox, InboxPolicy) or not isinstance(self.limits, IngestLimits):
            raise InvalidIngestConfig()
        _positive(self.max_root_length, 200)
        root = Path(os.path.abspath(self.workspace_root))
        try:
            info = os.lstat(root)
        except OSError:
            raise InvalidIngestConfig("the workspace root does not exist") from None
        if not stat.S_ISDIR(info.st_mode) or _is_reparse_point(info):
            raise InvalidIngestConfig("the workspace root must be a real directory")
        resolved = root.resolve(strict=True)
        if len(str(resolved)) > self.max_root_length:
            raise InvalidIngestConfig("the workspace root path is too long")
        if any(os.path.lexists(parent / ".git") for parent in (resolved, *resolved.parents)):
            raise InvalidIngestConfig("the workspace root must not be inside a Git repository")
        object.__setattr__(self, "workspace_root", resolved)
