"""T-008 acceptance criterion 11: the clauses that ``test_ingest_inbox.py`` does not pin down.

The clause-by-clause map is in docs/agent_handoff/T-008.md. Synthetic data only.
"""

from __future__ import annotations

import ast
import io
import os
import re
import time
from contextlib import suppress
from pathlib import Path

import pytest

from core.audit import AuditError, AuditLog
from core.ingest import inbox
from core.ingest.errors import (
    InboxFull,
    IngestStorageError,
    InvalidInboxId,
    InvalidIngestConfig,
)
from core.ingest.inbox import (
    InboxId,
    inbox_discard,
    inbox_list,
    inbox_report,
    inbox_save,
)
from core.ingest.limits import INBOX_MAX_PENDING_CEILING, INBOX_MAX_TOTAL_BYTES_CEILING
from core.ingest.service import ingest_pdf
from tests.support import ingest_fixtures as fx
from tests.support.job_fixtures import SimulatedCrash

CORE = Path(inbox.__file__).parents[1]


def save(config, audit, data: bytes = b"data") -> InboxId:
    return inbox_save(config, io.BytesIO(data), audit)


def snapshot(root: Path) -> dict[str, bytes | None]:
    folder = root / "inbox"
    return {
        p.name: p.read_bytes() if p.is_file() and not p.is_symlink() else None
        for p in folder.glob("*")
    }


def plant(root: Path, name: str, data: bytes = b"x", age_s: int = 0) -> Path:
    path = root / "inbox" / name
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(data)
    then = time.time() - age_s
    os.utime(path, (then, then))
    return path


def events(audit: AuditLog):
    return audit.iter_entries().entries


# ---- policy values are rejected at construction


@pytest.mark.parametrize(
    "field", ["max_total_bytes", "max_pending", "abandoned_after_s", "partial_after_s"]
)
@pytest.mark.parametrize("value", [0, -1])
def test_policy_rejects_zero_and_negative(field: str, value: int) -> None:
    with pytest.raises(InvalidIngestConfig):
        fx.policy(**{field: value})


def test_policy_ceilings_are_inclusive() -> None:
    fx.policy(max_total_bytes=INBOX_MAX_TOTAL_BYTES_CEILING, max_pending=INBOX_MAX_PENDING_CEILING)
    for over in (
        {"max_total_bytes": INBOX_MAX_TOTAL_BYTES_CEILING + 1},
        {"max_pending": INBOX_MAX_PENDING_CEILING + 1},
    ):
        with pytest.raises(InvalidIngestConfig):
            fx.policy(**over)


# ---- each limit alone, counting .part files; the sequential bound


@pytest.mark.parametrize("limit", [{"max_pending": 1}, {"max_total_bytes": 3}])
def test_a_part_file_counts_toward_each_limit(tmp_path: Path, limit: dict[str, int]) -> None:
    _, audit, _ = fx.workspace(tmp_path)
    plant(tmp_path, f"{'a' * 32}.part", b"xyz")
    before = snapshot(tmp_path)
    with pytest.raises(InboxFull):
        save(fx.make_config(tmp_path, **limit), audit, b"1")
    assert snapshot(tmp_path) == before and not events(audit)


def test_sequential_saves_never_exceed_the_limits(tmp_path: Path) -> None:
    _, audit, _ = fx.workspace(tmp_path)
    config = fx.make_config(tmp_path, max_total_bytes=20, max_pending=4)
    for size in (7, 7, 7, 6, 1, 1, 1):
        with suppress(InboxFull):
            save(config, audit, b"x" * size)
        kept = snapshot(tmp_path)
        assert len(kept) <= 4 and sum(len(v or b"") for v in kept.values()) <= 20


# ---- the overshoot is documented, and nothing promises a strict bound


def test_the_overshoot_is_documented_and_no_text_promises_a_strict_bound() -> None:
    """Every sentence in core/ingest that says hard, strict or guarantee about the inbox negates
    it. Comments are not part of the syntax tree; this covers docstrings and error text."""
    assert "crash during a save" in " ".join((inbox.__doc__ or "").split())
    claim = re.compile(r"\b(hard|strict|strictly|guarantee[ds]?)\b", re.IGNORECASE)
    topic = re.compile(r"max_pending|max_total_bytes|inbox|aggregate", re.IGNORECASE)
    negation = re.compile(r"\b(not|no|never)\b", re.IGNORECASE)
    checked = 0
    for path in (CORE / "ingest").glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
                continue
            for sentence in re.split(r"(?<=[.;:])\s+", " ".join(node.value.split())):
                if claim.search(sentence) and topic.search(sentence):
                    checked += 1
                    assert negation.search(sentence), (path.name, sentence)
    assert checked >= 2  # the module and policy docstrings; the scan is not vacuous


# ---- only the inbox module reaches the inbox directory


def test_no_other_module_in_core_opens_the_inbox() -> None:
    users = {
        path.name
        for path in CORE.rglob("*.py")
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Constant) and node.value == "inbox"
    }
    assert users == {"inbox.py"}


# ---- the Q8a crash points, classified with an injected clock


def test_q8a_crash_points_are_listed_and_classified_without_deletion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, audit, config = fx.workspace(tmp_path)
    real_unlink = inbox.GuardedDir.unlink

    def die(*args: object, **kwargs: object) -> None:
        raise SimulatedCrash

    def crash_saving(target: object, attribute: str, data: bytes) -> str:
        before = set(snapshot(tmp_path))
        monkeypatch.setattr(target, attribute, die)
        monkeypatch.setattr(inbox.GuardedDir, "unlink", lambda self, name: None)
        with pytest.raises(SimulatedCrash):
            save(config, audit, data)
        monkeypatch.undo()
        assert inbox.GuardedDir.unlink is real_unlink
        (name,) = set(snapshot(tmp_path)) - before
        return name.split(".")[0]

    during_save = crash_saving(inbox.GuardedDir, "publish", b"one")
    after_rename = crash_saving(audit, "append", b"two")
    holder_crashed = save(config, audit, b"three")  # the returned id is then forgotten
    data = fx.pdf()
    ingested = save(config, audit, data)  # crash after ingest, before discard
    ingest_pdf(store, fx.new_job(store), io.BytesIO(data), config=config)

    start = time.time()
    files, log = snapshot(tmp_path), (tmp_path / "audit.log").read_bytes()
    for later, expected, part_state in ((0, "pending", "pending"), (5000, "abandoned", "partial")):
        monkeypatch.setattr(inbox.time, "time", lambda now=start + later: now)
        listed = {e.inbox_id: e.state for e in inbox_list(config).entries}
        assert set(listed) == {during_save, after_rename, holder_crashed, ingested}
        report = {e.inbox_id: e.state for e in inbox_report(config, store).entries}
        assert report == {
            during_save: part_state,
            after_rename: expected,
            holder_crashed: expected,
            ingested: "redundant",
        }
    assert snapshot(tmp_path) == files and (tmp_path / "audit.log").read_bytes() == log


# ---- audit events: hashes only


def test_inbox_events_carry_hashes_only_and_no_job_prefix(tmp_path: Path) -> None:
    _, audit, config = fx.workspace(tmp_path)
    inbox_id = save(config, audit)
    inbox_discard(config, inbox_id, audit)
    assert inbox_discard(config, inbox_id, audit) is False
    saved, discarded = events(audit)  # exactly two: none for the no-op
    assert set(saved.object_hashes) == {"inbox_ref", "content"}
    assert set(discarded.object_hashes) == {"inbox_ref"}
    for event in (saved, discarded):
        assert event.job_id is None and not event.action.startswith("job.")
        assert all(re.fullmatch("[0-9a-f]{64}", h) for h in event.object_hashes.values())


# ---- audit failures and the recovery id


def refuse_append_and_unlink(monkeypatch: pytest.MonkeyPatch, audit: AuditLog) -> None:
    def fail(event: object) -> None:
        raise AuditError("injected")

    def held(self: inbox.GuardedDir, name: str) -> None:
        raise PermissionError("injected sharing violation")

    monkeypatch.setattr(audit, "append", fail)
    monkeypatch.setattr(inbox.GuardedDir, "unlink", held)


def test_a_cleaned_up_save_leaves_no_event_and_no_recovery_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, audit, config = fx.workspace(tmp_path)

    def fail(event: object) -> None:
        raise AuditError("injected")

    monkeypatch.setattr(audit, "append", fail)
    with pytest.raises(IngestStorageError) as caught:
        save(config, audit)
    assert not hasattr(caught.value, "recovery_id")
    assert snapshot(tmp_path) == {} and not events(audit)


# ---- unrecognised entries


def test_unrecognised_entries_are_counted_never_touched_and_removable_by_the_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    store, audit, config = fx.workspace(root)
    victim = tmp_path / "victim"
    victim.write_bytes(b"keep")
    folder = root / "inbox"
    foreign = ["Acme FY24.pdf", "notes.txt", f"{'A' * 32}.upload", f"{'a' * 31}.part"]
    for name in foreign:
        plant(root, name)
    (folder / "sub").mkdir()
    (folder / f"{'e' * 32}.upload").symlink_to(victim)
    entries = len(foreign) + 2
    before = snapshot(root)
    opened: list[str] = []
    real_open = inbox.GuardedDir.open_read
    monkeypatch.setattr(
        inbox.GuardedDir, "open_read", lambda s, n: opened.append(n) or real_open(s, n)
    )
    for view in (inbox_list(config), inbox_report(config, store)):
        assert view.unrecognised_entries == entries and view.entries == ()
        assert not any(word in repr(view) for word in ("Acme", "notes", "victim", "sub"))
    monkeypatch.setattr(inbox, "INBOX_SCAN_ENTRY_LIMIT", entries - 1)
    with pytest.raises(InboxFull) as caught:
        save(config, audit)
    assert f"{entries - 1} unrecognised entries" in str(caught.value)
    assert not any(word in str(caught.value) for word in ("Acme", "notes", "sub"))
    assert snapshot(root) == before and opened == [] and victim.read_bytes() == b"keep"
    # documented recovery: the host removes the foreign entries with its own tools
    (folder / "sub").rmdir()
    for path in folder.iterdir():
        path.unlink()
    assert inbox_list(config).unrecognised_entries == 0
    assert save(config, audit)


# ---- scan bound


def test_over_the_scan_bound_results_are_sorted_and_discards_restore_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, audit, config = fx.workspace(tmp_path)
    ids = [InboxId(letter * 32) for letter in "abcdef"]
    for inbox_id in ids:
        plant(tmp_path, f"{inbox_id}.upload")
    monkeypatch.setattr(inbox, "INBOX_SCAN_ENTRY_LIMIT", 4)
    before = snapshot(tmp_path)
    with pytest.raises(InboxFull, match="scan bound"):
        save(config, audit)
    for view in (inbox_list(config), inbox_report(config, store)):
        shown = [e.inbox_id for e in view.entries]
        assert view.truncated and len(shown) == 4 and shown == sorted(shown)
    assert snapshot(tmp_path) == before
    for inbox_id in shown[:2]:
        assert inbox_discard(config, inbox_id, audit)
    listing = inbox_list(config)
    assert not listing.truncated
    assert [e.inbox_id for e in listing.entries] == sorted(set(ids) - set(shown[:2]))


# ---- inbox_discard contract


@pytest.mark.parametrize("suffix", ["upload", "part"])
def test_discard_of_a_single_form_returns_true(tmp_path: Path, suffix: str) -> None:
    _, audit, config = fx.workspace(tmp_path)
    plant(tmp_path, f"{'a' * 32}.{suffix}")
    assert inbox_discard(config, InboxId("a" * 32), audit) is True
    assert snapshot(tmp_path) == {}


def test_discard_of_nothing_changes_nothing_twice(tmp_path: Path) -> None:
    _, audit, config = fx.workspace(tmp_path)
    save(config, audit)
    before, log = snapshot(tmp_path), (tmp_path / "audit.log").read_bytes()
    for _ in range(2):
        assert inbox_discard(config, InboxId("0" * 32), audit) is False
    assert snapshot(tmp_path) == before and (tmp_path / "audit.log").read_bytes() == log


def test_discard_leaves_near_identical_and_ancient_ids_alone(tmp_path: Path) -> None:
    _, audit, config = fx.workspace(tmp_path)
    target = "a" * 32
    others = ["a" * 31 + "b", "b" + "a" * 31, "c" * 32]
    for name in [target, *others]:
        for suffix in ("upload", "part"):
            plant(tmp_path, f"{name}.{suffix}", name.encode(), age_s=10**8)
    expected = {k: v for k, v in snapshot(tmp_path).items() if not k.startswith(target)}
    assert inbox_discard(config, InboxId(target), audit)
    assert snapshot(tmp_path) == expected


@pytest.mark.parametrize(
    "bad", ["../x", "a/b", "/etc/passwd", "A" * 32, "a" * 31, "a" * 33, "a" * 31 + "\x00", ""]
)
def test_hostile_ids_are_refused_before_any_filesystem_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bad: str
) -> None:
    _, audit, config = fx.workspace(tmp_path)

    def touched(*args: object, **kwargs: object) -> None:
        raise AssertionError("the filesystem was reached")

    monkeypatch.setattr(inbox, "guarded_dir", touched)
    for call in (inbox.inbox_open, lambda c, i: inbox_discard(c, i, audit)):
        with pytest.raises(InvalidInboxId):
            call(config, bad)


@pytest.mark.parametrize("suffix", ["upload", "part"])
@pytest.mark.parametrize("kind", ["symlink", "directory", "fifo"])
def test_discard_refuses_a_non_regular_entry_of_either_form(
    tmp_path: Path, suffix: str, kind: str
) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    _, audit, config = fx.workspace(root)
    victim = tmp_path / "victim"
    victim.write_bytes(b"keep")
    (root / "inbox").mkdir()
    planted = root / "inbox" / f"{'d' * 32}.{suffix}"
    if kind == "symlink":
        planted.symlink_to(victim)
    elif kind == "directory":
        planted.mkdir()
    else:
        os.mkfifo(planted)
    with pytest.raises(IngestStorageError):
        inbox_discard(config, InboxId("d" * 32), audit)
    assert os.path.lexists(planted) and victim.read_bytes() == b"keep" and not events(audit)
