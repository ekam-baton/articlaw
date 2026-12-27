"""T-008: workspace guard, file modes and the POSIX durability order."""

from __future__ import annotations

import io
import os
import stat
from pathlib import Path

import pytest

from core.ingest import paths, service
from core.ingest.errors import IngestStorageError
from core.ingest.paths import guarded_dir
from core.ingest.service import ingest_pdf
from core.job_store import InputNotFound, JobStore
from tests.support import ingest_fixtures as fx

posix_only = pytest.mark.skipif(os.name != "posix", reason="POSIX modes and dir_fd")


def ingest(store: JobStore, job: str, config, data: bytes | None = None):
    return ingest_pdf(store, job, io.BytesIO(data or fx.pdf()), config=config)


@pytest.mark.parametrize("part", ["..", ".", "a/b", "/abs", "", "a..b", "x\x00y"])
def test_unsafe_components_are_refused(tmp_path: Path, part: str) -> None:
    with pytest.raises(IngestStorageError), guarded_dir(tmp_path, part, create=True):
        pass
    assert list(tmp_path.iterdir()) == []


@posix_only
@pytest.mark.parametrize("level", ["jobs", "job", "input", "scratch"])
def test_symlinked_directory_is_refused(tmp_path: Path, level: str) -> None:
    root, outside = tmp_path / "ws", tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    store, _, config = fx.workspace(root)
    job = fx.new_job(store)
    target = {
        "jobs": root / "jobs",
        "job": root / "jobs" / job,
        "input": root / "jobs" / job / "input",
        "scratch": root / "jobs" / job / "scratch",
    }[level]
    target.parent.mkdir(parents=True, exist_ok=True)
    target.symlink_to(outside, target_is_directory=True)
    with pytest.raises(IngestStorageError):
        ingest(store, job, config)
    assert list(outside.rglob("*")) == []
    with pytest.raises(InputNotFound):
        store.get_input(job)


def test_a_file_where_a_directory_is_expected(tmp_path: Path) -> None:
    store, _, config = fx.workspace(tmp_path)
    (tmp_path / "jobs").write_text("x")
    with pytest.raises(IngestStorageError):
        ingest(store, fx.new_job(store), config)


@posix_only
@pytest.mark.parametrize("kind", ["symlink", "hardlink"])
def test_planted_destination_is_refused(tmp_path: Path, kind: str) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    store, _, config = fx.workspace(root)
    job = fx.new_job(store)
    data = fx.pdf()
    victim = tmp_path / "victim"
    victim.write_bytes(b"keep")
    directory = root / "jobs" / job / "input"
    directory.mkdir(parents=True)
    import hashlib

    name = directory / f"{hashlib.sha256(data).hexdigest()}.pdf"
    if kind == "symlink":
        name.symlink_to(victim)
    else:
        os.link(victim, name)
    with pytest.raises(IngestStorageError):
        ingest(store, job, config, data)
    assert victim.read_bytes() == b"keep"


@posix_only
def test_modes_are_owner_only(tmp_path: Path) -> None:
    old = os.umask(0)
    try:
        store, _, config = fx.workspace(tmp_path)
        job = fx.new_job(store)
        ingest(store, job, config)
    finally:
        os.umask(old)
    for path in (tmp_path / "jobs").rglob("*"):
        expected = 0o700 if path.is_dir() else 0o600
        assert stat.S_IMODE(path.stat().st_mode) == expected, path
    assert stat.S_IMODE((tmp_path / "jobs").stat().st_mode) == 0o700


# ------------------------------------------------------------------ durability order


def record_calls(monkeypatch: pytest.MonkeyPatch, root: Path, job: str) -> list[str]:
    calls: list[str] = []
    real_fsync, real_replace, real_ingest = os.fsync, os.replace, JobStore.ingest_job
    names = {
        root: "W",
        root / "jobs": "jobs",
        root / "jobs" / job: "J",
        root / "jobs" / job / "input": "input",
    }

    def fsync(fd: int) -> None:
        target = Path(os.readlink(f"/proc/self/fd/{fd}"))
        if target.suffix == ".part":
            calls.append("file")
        elif target in names:
            calls.append(names[target])
        elif target.name not in ("audit.log", root.name):
            calls.append(str(target))
        real_fsync(fd)

    def replace(*args: object, **kwargs: object) -> None:
        calls.append("replace")
        real_replace(*args, **kwargs)  # type: ignore[arg-type]

    def commit(self: JobStore, *args: object, **kwargs: object):
        calls.append("commit")
        monkeypatch.setattr(os, "fsync", real_fsync)  # the audit log syncs its own file
        return real_ingest(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(os, "replace", replace)
    monkeypatch.setattr(JobStore, "ingest_job", commit)
    return calls


proc_only = pytest.mark.skipif(not Path("/proc/self/fd").is_dir(), reason="needs /proc")


@proc_only
@pytest.mark.parametrize(
    ("existing", "expected"),
    [
        ([], ["input", "J", "jobs", "W"]),
        (["jobs"], ["input", "J", "jobs"]),
        (["jobs", "J", "input"], ["input", "J"]),
        (["jobs", "J", "input", "scratch"], ["input"]),
    ],
)
def test_directory_sync_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, existing: list[str], expected: list[str]
) -> None:
    store, _, config = fx.workspace(tmp_path)
    job = fx.new_job(store)
    where = {
        "jobs": tmp_path / "jobs",
        "J": tmp_path / "jobs" / job,
        "input": tmp_path / "jobs" / job / "input",
        "scratch": tmp_path / "jobs" / job / "scratch",
    }
    for name in existing:
        where[name].mkdir()
    calls = record_calls(monkeypatch, tmp_path, job)
    ingest(store, job, config)
    assert calls == ["file", "replace", *expected, "commit"]


@proc_only
def test_repeat_call_syncs_input_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store, _, config = fx.workspace(tmp_path)
    job = fx.new_job(store)
    ingest(store, job, config)
    calls = record_calls(monkeypatch, tmp_path, job)
    ingest(store, job, config)
    assert calls == ["file", "input", "commit"]  # commit is the idempotent replay


@posix_only
@pytest.mark.parametrize("fail_at", [1, 2, 3, 4])
def test_failed_directory_sync_prevents_the_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fail_at: int
) -> None:
    store, _, config = fx.workspace(tmp_path)
    job = fx.new_job(store)
    seen = {"n": 0}
    real = paths.GuardedDir.fsync

    def fsync(self: paths.GuardedDir) -> None:
        seen["n"] += 1
        if seen["n"] == fail_at:
            raise OSError("injected")
        real(self)

    monkeypatch.setattr(paths.GuardedDir, "fsync", fsync)
    with pytest.raises(IngestStorageError):
        ingest(store, job, config)
    assert store.get_job(job).transitions == 1


def test_crash_at_publish_leaves_no_commit_and_no_part(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _, config = fx.workspace(tmp_path)
    job = fx.new_job(store)

    def full(*args: object) -> None:
        raise OSError(28, "no space left")

    monkeypatch.setattr(service, "_publish", full)
    with pytest.raises(IngestStorageError):
        ingest(store, job, config)
    assert fx.job_files(tmp_path, job) == []
    monkeypatch.undo()
    assert ingest(store, job, config).page_count == 1


def test_reparse_point_is_treated_as_a_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Simulated: real Windows junctions have not been exercised."""
    from types import SimpleNamespace

    junction = SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=0x400)
    assert paths._is_link(junction)  # type: ignore[arg-type]
    (tmp_path / "jobs").mkdir()
    monkeypatch.setattr(paths, "_is_link", lambda info: True)
    with pytest.raises(IngestStorageError), guarded_dir(tmp_path, "jobs"):
        pass
