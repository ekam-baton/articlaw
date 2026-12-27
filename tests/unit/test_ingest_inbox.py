"""T-008: the upload inbox (design record Q8 and Q8a)."""

from __future__ import annotations

import ast
import dataclasses
import hashlib
import io
import logging
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from core.audit import AuditError, AuditLog
from core.ingest import inbox
from core.ingest.errors import (
    EmptyFile,
    FileTooLarge,
    InboxFull,
    InboxNotFound,
    IngestStorageError,
    InvalidInboxId,
)
from core.ingest.inbox import (
    InboxId,
    InboxSaveUnrecorded,
    inbox_discard,
    inbox_list,
    inbox_open,
    inbox_report,
    inbox_save,
)
from core.ingest.limits import IngestLimits
from core.ingest.service import ingest_pdf
from tests.support import ingest_fixtures as fx
from tests.support.job_fixtures import SimulatedCrash, make_store

UNKNOWN = InboxId("0" * 32)


def save(config, audit, data: bytes = b"data") -> InboxId:
    return inbox_save(config, io.BytesIO(data), audit)


def names(root: Path) -> list[str]:
    return sorted(p.name for p in (root / "inbox").glob("*"))


def actions(audit: AuditLog) -> list[str]:
    return [e.action for e in audit.iter_entries().entries]


def age(root: Path, name: str, seconds: int) -> None:
    then = time.time() - seconds
    os.utime(root / "inbox" / name, (then, then))


def broken_audit(monkeypatch: pytest.MonkeyPatch, audit: AuditLog) -> None:
    def fail(event: object) -> None:
        raise AuditError("injected")

    monkeypatch.setattr(audit, "append", fail)


def test_save_open_discard_and_audit_hashes_only(tmp_path: Path) -> None:
    _, audit, config = fx.workspace(tmp_path)
    data = fx.pdf()
    inbox_id = save(config, audit, data)
    assert names(tmp_path) == [f"{inbox_id}.upload"]
    with inbox_open(config, inbox_id) as handle:
        assert handle.read() == data
        assert not handle.writable()
    assert inbox_discard(config, inbox_id, audit) is True
    assert inbox_discard(config, inbox_id, audit) is False
    saved, discarded = audit.iter_entries().entries
    assert (saved.action, discarded.action) == ("inbox.saved", "inbox.discarded")
    assert saved.object_hashes["content"] == hashlib.sha256(data).hexdigest()
    assert saved.object_hashes["inbox_ref"] == discarded.object_hashes["inbox_ref"]
    assert inbox_id not in saved.line().decode()


@pytest.mark.parametrize("bad", ["../x", "", "A" * 32, "0" * 31, "0" * 33, "0" * 32 + "\n"])
def test_invalid_ids_are_rejected(tmp_path: Path, bad: str) -> None:
    _, audit, config = fx.workspace(tmp_path)
    with pytest.raises(InvalidInboxId):
        InboxId(bad)
    for call in (lambda: inbox_open(config, bad), lambda: inbox_discard(config, bad, audit)):
        with pytest.raises(InvalidInboxId):
            call()


def test_unknown_id_and_missing_inbox(tmp_path: Path) -> None:
    store, audit, config = fx.workspace(tmp_path)
    assert inbox_list(config).entries == ()
    assert inbox_report(config, store).entries == ()
    assert inbox_discard(config, UNKNOWN, audit) is False
    with pytest.raises(InboxNotFound):
        inbox_open(config, UNKNOWN)
    assert not (tmp_path / "inbox").exists()


def test_save_applies_the_size_rules(tmp_path: Path) -> None:
    _, audit, _ = fx.workspace(tmp_path)
    config = fx.make_config(tmp_path, limits=IngestLimits(max_bytes=4))
    with pytest.raises(FileTooLarge):
        save(config, audit, b"12345")
    with pytest.raises(EmptyFile):
        save(config, audit, b"")
    assert names(tmp_path) == [] and actions(audit) == []


def test_count_limit_rejects_and_keeps_everything(tmp_path: Path) -> None:
    _, audit, _ = fx.workspace(tmp_path)
    config = fx.make_config(tmp_path, max_pending=2)
    kept = [save(config, audit), save(config, audit)]
    with pytest.raises(InboxFull):
        save(config, audit)
    assert names(tmp_path) == sorted(f"{i}.upload" for i in kept)


def test_byte_limit_post_write_check_withdraws_own_file_only(tmp_path: Path) -> None:
    _, audit, _ = fx.workspace(tmp_path)
    config = fx.make_config(tmp_path, max_total_bytes=10)
    first = save(config, audit, b"x" * 6)
    with pytest.raises(InboxFull):
        save(config, audit, b"y" * 5)  # admitted before the write, too big after it
    assert names(tmp_path) == [f"{first}.upload"]
    second = save(config, audit, b"z" * 4)  # exactly at the limit is allowed
    with pytest.raises(InboxFull):
        save(config, audit, b"w")
    assert names(tmp_path) == sorted([f"{first}.upload", f"{second}.upload"])


def test_crash_leftover_counts_until_discarded(tmp_path: Path) -> None:
    _, audit, _ = fx.workspace(tmp_path)
    config = fx.make_config(tmp_path, max_pending=1, max_total_bytes=3)
    (tmp_path / "inbox").mkdir()
    leftover = InboxId("a" * 32)
    (tmp_path / "inbox" / f"{leftover}.part").write_bytes(b"x" * 100)
    with pytest.raises(InboxFull):
        save(config, audit, b"1")
    age(tmp_path, f"{leftover}.part", 500)
    assert inbox_list(config).entries[0].state == "partial"
    assert inbox_discard(config, leftover, audit)
    assert save(config, audit, b"1")


def test_discard_removes_both_forms_of_one_id_only(tmp_path: Path) -> None:
    _, audit, config = fx.workspace(tmp_path)
    other = save(config, audit)
    both = InboxId("b" * 32)
    for suffix in ("upload", "part"):
        (tmp_path / "inbox" / f"{both}.{suffix}").write_bytes(b"x")
    assert inbox_discard(config, both, audit)
    assert names(tmp_path) == [f"{other}.upload"]


def test_open_never_returns_a_partial_upload(tmp_path: Path) -> None:
    _, _, config = fx.workspace(tmp_path)
    (tmp_path / "inbox").mkdir()
    (tmp_path / "inbox" / f"{'c' * 32}.part").write_bytes(b"x")
    with pytest.raises(InboxNotFound):
        inbox_open(config, InboxId("c" * 32))


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "directory"])
def test_non_plain_entries_are_never_opened_or_removed(tmp_path: Path, kind: str) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    store, audit, config = fx.workspace(root)
    victim = tmp_path / "victim"
    victim.write_bytes(b"keep")
    (root / "inbox").mkdir()
    planted = root / "inbox" / f"{'d' * 32}.upload"
    if kind == "symlink":
        planted.symlink_to(victim)
    elif kind == "hardlink":
        os.link(victim, planted)
    else:
        planted.mkdir()
    (root / "inbox" / f"{'d' * 32}.part").write_bytes(b"x")
    with pytest.raises(IngestStorageError):
        inbox_open(config, InboxId("d" * 32))
    with pytest.raises(IngestStorageError):
        inbox_discard(config, InboxId("d" * 32), audit)
    assert len(names(root)) == 2 and victim.read_bytes() == b"keep"
    listing = inbox_list(config)
    report = inbox_report(config, store)
    assert listing.unrecognised_entries == report.unrecognised_entries == 1
    assert [e.state for e in listing.entries] == ["pending"]  # only the .part
    assert [e.state for e in report.entries] == ["pending"]
    assert actions(audit) == []


def test_audit_failure_removes_the_upload(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, audit, config = fx.workspace(tmp_path)
    broken_audit(monkeypatch, audit)
    with pytest.raises(IngestStorageError) as caught:
        save(config, audit)
    assert not isinstance(caught.value, InboxSaveUnrecorded)
    assert names(tmp_path) == []
    assert actions(audit) == []


def test_unrecordable_and_unremovable_upload_returns_a_hidden_recovery_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, audit, config = fx.workspace(tmp_path)
    broken_audit(monkeypatch, audit)
    real = inbox.GuardedDir.unlink

    def refuse(self: inbox.GuardedDir, name: str) -> None:
        if name.endswith(".upload"):
            raise OSError("injected")
        real(self, name)

    monkeypatch.setattr(inbox.GuardedDir, "unlink", refuse)
    with pytest.raises(InboxSaveUnrecorded) as caught:
        save(config, audit)
    monkeypatch.undo()
    error = caught.value
    assert isinstance(error, IngestStorageError)
    other = InboxSaveUnrecorded(InboxId("f" * 32))
    assert str(error) == str(other)
    assert repr(error) == repr(other)
    assert error.args == other.args
    assert names(tmp_path) == [f"{error.recovery_id}.upload"]
    for text in (str(error), repr(error), repr(error.args), repr(error.__cause__)):
        assert error.recovery_id not in text and str(tmp_path) not in text
        assert re.search(r"[0-9a-f]{32}", text) is None
    with pytest.raises(AttributeError):
        error.recovery_id = UNKNOWN  # type: ignore[misc]
    with inbox_open(config, error.recovery_id) as handle:
        assert handle.read() == b"data"
    # still visible, still counted, and never recorded as saved
    store, _ = make_store(tmp_path)
    for view in (inbox_list(config), inbox_report(config, store)):
        assert [(e.inbox_id, e.size_bytes) for e in view.entries] == [(error.recovery_id, 4)]
    assert inbox_report(config, store).entries[0].state == "pending"
    assert actions(audit) == []
    for limit in ({"max_pending": 1}, {"max_total_bytes": 4}):
        with pytest.raises(InboxFull):
            save(fx.make_config(tmp_path, **limit), audit)
    assert names(tmp_path) == [f"{error.recovery_id}.upload"]
    assert inbox_discard(config, error.recovery_id, audit)
    assert actions(audit) == ["inbox.discarded"]
    assert inbox_discard(config, error.recovery_id, audit) is False
    assert actions(audit) == ["inbox.discarded"]
    assert save(fx.make_config(tmp_path, max_pending=1, max_total_bytes=4), audit)


def test_discard_reports_an_audit_failure_after_removing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, audit, config = fx.workspace(tmp_path)
    inbox_id = save(config, audit)
    broken_audit(monkeypatch, audit)
    with pytest.raises(IngestStorageError):
        inbox_discard(config, inbox_id, audit)
    assert names(tmp_path) == []
    assert inbox_discard(config, inbox_id, audit) is False
    assert actions(audit) == ["inbox.saved"]


@pytest.mark.parametrize("point", ["write", "rename", "audit"])
def test_crash_during_save_leaves_a_listed_leftover(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, point: str
) -> None:
    """A real crash runs no cleanup, so the cleanup is disabled as well."""
    _, audit, config = fx.workspace(tmp_path)

    def die(*args: object, **kwargs: object) -> None:
        raise SimulatedCrash

    monkeypatch.setattr(inbox.GuardedDir, "unlink", lambda self, name: None)
    if point == "write":
        monkeypatch.setattr(os, "fsync", die)
    elif point == "rename":
        monkeypatch.setattr(inbox.GuardedDir, "publish", die)
    else:
        monkeypatch.setattr(audit, "append", die)
    with pytest.raises(SimulatedCrash):
        save(config, audit)
    monkeypatch.undo()
    (entry,) = inbox_list(config).entries
    assert names(tmp_path)[0].endswith(".upload" if point == "audit" else ".part")
    assert inbox_discard(config, entry.inbox_id, audit)


def test_report_classifies_and_never_deletes(tmp_path: Path) -> None:
    store, audit, config = fx.workspace(tmp_path)
    data = fx.pdf()
    ids = {
        k: save(config, audit, d)
        for k, d in [("redundant", data), ("abandoned", b"old"), ("pending", b"new")]
    }
    ingest_pdf(store, fx.new_job(store), io.BytesIO(data), config=config)
    age(tmp_path, f"{ids['abandoned']}.upload", 5000)
    age(tmp_path, f"{ids['redundant']}.upload", 5000)
    part = InboxId("e" * 32)
    (tmp_path / "inbox" / f"{part}.part").write_bytes(b"x")
    age(tmp_path, f"{part}.part", 200)
    before, events = names(tmp_path), actions(audit)
    report = inbox_report(config, store)
    states = {e.inbox_id: e.state for e in report.entries}
    assert states == {**{v: k for k, v in ids.items()}, part: "partial"}
    assert [e.inbox_id for e in report.entries] == sorted(states)
    assert not report.truncated and report.unclassified == 0
    assert names(tmp_path) == before and actions(audit) == events


@pytest.mark.parametrize("late_state", ["abandoned", "redundant"])
def test_report_stops_at_the_byte_budget_without_classifying_unhashed_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, late_state: str
) -> None:
    store, _, config = fx.workspace(tmp_path)
    inbox_dir = tmp_path / "inbox"
    inbox_dir.mkdir()
    first, second, late, partial = (
        InboxId("0" * 32),
        InboxId("1" * 32),
        InboxId("f" * 32),
        InboxId("e" * 32),
    )
    (inbox_dir / f"{first}.upload").write_bytes(b"x" * 10)
    (inbox_dir / f"{second}.upload").write_bytes(b"y" * 10)
    if late_state == "abandoned":
        late_data = b"z" * 10
    else:
        late_data = fx.pdf()
        ingest_pdf(store, fx.new_job(store), io.BytesIO(late_data), config=config)
    (inbox_dir / f"{late}.upload").write_bytes(late_data)
    (inbox_dir / f"{partial}.part").write_bytes(b"partial")
    age(tmp_path, f"{partial}.part", config.inbox.partial_after_s + 1)
    if late_state == "abandoned":
        age(tmp_path, f"{late}.upload", config.inbox.abandoned_after_s + 1)

    monkeypatch.setattr(inbox, "INBOX_REPORT_MAX_BYTES", 25)
    bytes_read: list[int] = []
    opened: list[str] = []
    real = inbox.GuardedDir.open_read

    def counting(self: inbox.GuardedDir, name: str):
        opened.append(name)
        handle = real(self, name)
        original = handle.read

        def read(size: int = -1) -> bytes:
            chunk = original(size)
            bytes_read.append(len(chunk))
            return chunk

        handle.read = read  # type: ignore[method-assign]
        return handle

    monkeypatch.setattr(inbox.GuardedDir, "open_read", counting)
    report = inbox_report(config, store)
    assert report.truncated and report.truncation == ("byte_budget",)
    assert report.unclassified == 1
    assert late not in {entry.inbox_id for entry in report.entries}
    assert [entry.inbox_id for entry in report.entries] == [first, second, partial]
    assert report.entries[-1].state == "partial"
    assert opened == [f"{first}.upload", f"{second}.upload"]
    assert sum(bytes_read) <= 25


@pytest.mark.parametrize("extra", [-1, 0, 1])
def test_scan_is_bounded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extra: int) -> None:
    store, audit, config = fx.workspace(tmp_path)
    monkeypatch.setattr(inbox, "INBOX_SCAN_ENTRY_LIMIT", 4)
    (tmp_path / "inbox").mkdir()
    for number in range(4 + extra):
        (tmp_path / "inbox" / f"junk-{number}").write_bytes(b"x")
    listing = inbox_list(config)
    assert listing.unrecognised_entries == min(4, 4 + extra)
    assert listing.truncated is (extra > 0)
    assert inbox_report(config, store).truncation == (("scan_limit",) if extra > 0 else ())
    if extra > 0:
        with pytest.raises(InboxFull, match="scan bound"):
            save(config, audit)
        assert len(names(tmp_path)) == 5
    else:
        inbox_id = InboxId("f" * 32)
        assert inbox_discard(config, inbox_id, audit) is False


def test_scan_bound_recovers_after_discarding_visible_uploads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, audit, config = fx.workspace(tmp_path)
    monkeypatch.setattr(inbox, "INBOX_SCAN_ENTRY_LIMIT", 2)
    inbox_dir = tmp_path / "inbox"
    inbox_dir.mkdir()
    ids = [InboxId(char * 32) for char in "abc"]
    for inbox_id in ids:
        (inbox_dir / f"{inbox_id}.upload").write_bytes(b"x")
    listing = inbox_list(config)
    assert listing.truncated and len(listing.entries) == 2
    assert [entry.inbox_id for entry in listing.entries] == sorted(
        entry.inbox_id for entry in listing.entries
    )
    discarded = listing.entries[0].inbox_id
    assert inbox_discard(config, discarded, audit)
    complete = inbox_list(config)
    assert not complete.truncated and len(complete.entries) == 2
    assert [entry.inbox_id for entry in complete.entries] == sorted(set(ids) - {discarded})


def test_foreign_entry_host_cleanup_restores_scan_admission(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, audit, config = fx.workspace(tmp_path)
    monkeypatch.setattr(inbox, "INBOX_SCAN_ENTRY_LIMIT", 2)
    inbox_dir = tmp_path / "inbox"
    inbox_dir.mkdir()
    foreign = [inbox_dir / f"foreign-{i}" for i in range(3)]
    for path in foreign:
        path.write_bytes(b"hostile")
    listing = inbox_list(config)
    report = inbox_report(config, store)
    assert listing.truncated and listing.unrecognised_entries == 2
    assert report.truncated and report.unrecognised_entries == 2
    with pytest.raises(InboxFull, match="scan bound"):
        save(config, audit)
    for path in foreign:
        path.unlink()  # host-side administrator cleanup
    assert not inbox_list(config).truncated
    assert inbox_list(config).unrecognised_entries == 0
    assert save(config, audit)


@pytest.mark.parametrize(
    "bad",
    ["a/b", "a\\b", "/etc/passwd", "a" * 31 + "A", "١" * 32, "0" * 31 + "\x00", "Acme FY24.pdf"],
)
def test_more_hostile_ids(tmp_path: Path, bad: str) -> None:
    _, audit, config = fx.workspace(tmp_path)
    for call in (lambda: inbox_open(config, bad), lambda: inbox_discard(config, bad, audit)):
        with pytest.raises(InvalidInboxId):
            call()
    assert not (tmp_path / "inbox").exists()


def test_concurrent_saves_keep_the_documented_invariants(tmp_path: Path) -> None:
    """Best-effort admission, not a hard limit: each save returns an id with a file, or raises."""
    fx.workspace(tmp_path)
    writers, size, limit = 8, 100, 250
    config = fx.make_config(
        tmp_path, limits=IngestLimits(max_bytes=size), max_total_bytes=limit, max_pending=1000
    )

    def one(_: int) -> InboxId | None:
        try:
            return inbox_save(config, io.BytesIO(b"x" * size), AuditLog(tmp_path / "audit.log"))
        except InboxFull:
            return None

    with ThreadPoolExecutor(writers) as pool:
        results = list(pool.map(one, range(writers)))
    kept = [r for r in results if r is not None]
    assert sorted(f"{i}.upload" for i in kept) == names(tmp_path)
    total = sum(p.stat().st_size for p in (tmp_path / "inbox").iterdir())
    assert total <= limit + writers * size


def test_only_discard_and_the_save_cleanup_can_remove_an_inbox_file() -> None:
    """Static check: every removal call in the module sits in one of the two expected functions."""
    tree = ast.parse(Path(inbox.__file__).read_text(encoding="utf-8"))
    removers = {"unlink", "remove", "rmdir", "rmtree", "replace", "rename"}
    found = {
        function.name
        for function in ast.walk(tree)
        if isinstance(function, ast.FunctionDef)
        for node in ast.walk(function)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in removers
    }
    assert found == {"inbox_save", "inbox_discard"}  # save withdraws only its own file


def test_a_full_inbox_never_evicts(tmp_path: Path) -> None:
    store, audit, _ = fx.workspace(tmp_path)
    config = fx.make_config(tmp_path, max_pending=1)
    kept = save(config, audit)
    age(tmp_path, f"{kept}.upload", 10_000_000)
    for _ in range(3):
        with pytest.raises(InboxFull) as caught:
            save(config, audit)
        assert not {"hard", "strict", "guarantee"} & set(str(caught.value).lower().split())
    inbox_list(config)
    inbox_report(config, store)
    assert names(tmp_path) == [f"{kept}.upload"]


def test_listing_exposes_only_id_size_age_and_state(tmp_path: Path) -> None:
    store, audit, config = fx.workspace(tmp_path)
    save(config, audit)
    before = (tmp_path / "audit.log").read_bytes()
    for view in (inbox_list(config), inbox_report(config, store)):
        (entry,) = view.entries
        assert {f.name for f in dataclasses.fields(entry)} == {
            "inbox_id",
            "size_bytes",
            "age_s",
            "state",
        }
    assert (tmp_path / "audit.log").read_bytes() == before


def test_discard_interrupted_between_the_two_files_is_completed_by_a_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, audit, config = fx.workspace(tmp_path)
    (tmp_path / "inbox").mkdir()
    both = InboxId("b" * 32)
    for suffix in ("upload", "part"):
        (tmp_path / "inbox" / f"{both}.{suffix}").write_bytes(b"x")
    real = inbox.GuardedDir.unlink
    calls: list[str] = []

    def second_fails(self: inbox.GuardedDir, name: str) -> None:
        calls.append(name)
        if len(calls) == 2:
            raise OSError("injected")
        real(self, name)

    monkeypatch.setattr(inbox.GuardedDir, "unlink", second_fails)
    with pytest.raises(IngestStorageError):
        inbox_discard(config, both, audit)
    monkeypatch.undo()
    assert len(names(tmp_path)) == 1
    assert inbox_discard(config, both, audit) is True
    assert names(tmp_path) == []


def test_recovery_id_names_the_new_file_among_others_and_is_not_logged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _, audit, config = fx.workspace(tmp_path)
    older = [save(config, audit), save(config, audit)]
    broken_audit(monkeypatch, audit)

    def refuse(self: inbox.GuardedDir, name: str) -> None:
        raise OSError("injected")

    monkeypatch.setattr(inbox.GuardedDir, "unlink", refuse)
    with caplog.at_level(logging.DEBUG), pytest.raises(InboxSaveUnrecorded) as caught:
        save(config, audit)
    monkeypatch.undo()
    recovery = caught.value.recovery_id
    assert recovery not in older
    assert sorted(names(tmp_path)) == sorted(f"{i}.upload" for i in [*older, recovery])
    assert recovery not in caplog.text
    assert recovery.encode() not in (tmp_path / "audit.log").read_bytes()
    assert inbox_discard(config, recovery, audit)
    assert names(tmp_path) == sorted(f"{i}.upload" for i in older)


def test_crash_before_the_post_write_scan_overshoots_until_discarded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The documented best-effort bound: a real save that dies leaves the inbox over its limit."""
    _, audit, _ = fx.workspace(tmp_path)
    config = fx.make_config(tmp_path, max_total_bytes=10)
    kept = save(config, audit, b"x" * 6)

    def die(*args: object, **kwargs: object) -> None:
        raise SimulatedCrash

    monkeypatch.setattr(inbox.GuardedDir, "publish", die)  # bytes written, no second scan yet
    monkeypatch.setattr(inbox.GuardedDir, "unlink", lambda self, name: None)  # no cleanup ran
    with pytest.raises(SimulatedCrash):
        save(config, audit, b"y" * 8)
    monkeypatch.undo()
    left = names(tmp_path)
    assert sum((tmp_path / "inbox" / n).stat().st_size for n in left) == 14  # over the limit of 10
    (part,) = [e for e in inbox_list(config).entries if e.inbox_id != kept]
    assert part.size_bytes == 8
    for _ in range(2):
        with pytest.raises(InboxFull):
            save(config, audit, b"z")
        assert names(tmp_path) == left
    assert inbox_discard(config, part.inbox_id, audit)
    assert save(config, audit, b"z" * 4)
    assert len(names(tmp_path)) == 2


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        ("partial", "partial"),
        ("pending", "pending"),
        ("abandoned", "abandoned"),
        ("redundant", "redundant"),
    ],
)
def test_crash_leftovers_are_classified_without_deletion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, expected: str
) -> None:
    root = tmp_path / mode
    root.mkdir()
    store, audit, config = fx.workspace(root)
    data = fx.pdf() if mode == "redundant" else b"data"

    def die(*args: object, **kwargs: object) -> None:
        raise SimulatedCrash

    monkeypatch.setattr(inbox.GuardedDir, "unlink", lambda self, name: None)
    if mode == "partial":
        monkeypatch.setattr(os, "fsync", die)
    else:
        monkeypatch.setattr(audit, "append", die)
    with pytest.raises(SimulatedCrash):
        save(config, audit, data)
    monkeypatch.undo()

    (name,) = names(root)
    if mode in ("partial", "abandoned"):
        threshold = (
            config.inbox.partial_after_s if mode == "partial" else config.inbox.abandoned_after_s
        )
        age(root, name, threshold + 1)
    if mode == "redundant":
        ingest_pdf(store, fx.new_job(store), io.BytesIO(data), config=config)

    before = names(root)
    listing = inbox_list(config)
    report = inbox_report(config, store)
    assert len(listing.entries) == len(report.entries) == 1
    assert listing.entries[0].state in ("pending", "partial")
    assert report.entries[0].state == expected
    assert names(root) == before
