"""T-008: ingest_pdf behaviour, rejections, passwords and leak scans."""

from __future__ import annotations

import ast
import copy
import hashlib
import inspect
import io
import logging
import os
import pickle
from pathlib import Path

import pytest

from core.ingest import inbox, service
from core.ingest import probe as probe_module
from core.ingest.errors import (
    AlreadyIngested,
    EmptyFile,
    FileTooLarge,
    InvalidIngestConfig,
    InvalidUploadName,
    JobNotIngestable,
    NotAPdf,
    PageLimitExceeded,
    PasswordRequired,
    WrongPassword,
)
from core.ingest.limits import InboxPolicy, IngestConfig, IngestLimits
from core.ingest.names import validate_upload_name
from core.ingest.secret import PdfPassword
from core.ingest.service import ingest_pdf, verify_staged_input
from core.job_store import InputUnavailable, JobNotFound, JobReason, JobStore, Stage
from core.state_machine import JobState
from tests.support import ingest_fixtures as fx

CORE_INGEST = Path(service.__file__).parent


def ingest(store: JobStore, job: str, data: bytes, config: IngestConfig, **kwargs: object):
    return ingest_pdf(store, job, io.BytesIO(data), config=config, **kwargs)  # type: ignore[arg-type]


# ------------------------------------------------------------------ accept


def test_accepts_records_and_stages_content_addressed(tmp_path: Path) -> None:
    store, audit, config = fx.workspace(tmp_path)
    job, data = fx.new_job(store), fx.pdf(3)
    view = ingest(store, job, data, config, upload_name="statement.pdf")
    sha = hashlib.sha256(data).hexdigest()
    assert (view.input_sha256, view.size_bytes, view.page_count) == (sha, len(data), 3)
    assert (view.encrypted, view.encryption, view.sensitivity) == (
        False,
        "none",
        "client_confidential",
    )
    assert fx.job_files(tmp_path, job) == [f"input/{sha}.pdf"]
    assert (tmp_path / "jobs" / job / "input" / f"{sha}.pdf").read_bytes() == data
    assert store.get_job(job).state is JobState.INGESTED
    assert store.get_input(job) == view
    verify_staged_input(config, view)
    event = [e for e in audit.iter_entries().entries if e.action == "job.transition.ingested"]
    assert len(event) == 1 and "inp" in event[0].object_hashes
    assert store.checkpoints(job) == ((2, "ingest"),)


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (b"", "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"),
        (b"abc", "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"),
        (bytes(3 * service.CHUNK + 5), hashlib.sha256(bytes(3 * service.CHUNK + 5)).hexdigest()),
    ],
)
def test_streaming_hash_vectors(tmp_path: Path, data: bytes, expected: str) -> None:
    with (tmp_path / "part").open("w+b") as target:
        if not data:
            with pytest.raises(EmptyFile):
                service.copy_and_hash(io.BytesIO(data), target, 10)
            assert hashlib.sha256(data).hexdigest() == expected
        else:
            assert service.copy_and_hash(io.BytesIO(data), target, 10**8) == (expected, len(data))


# ------------------------------------------------------------------ reject


class Endless(io.RawIOBase):
    def __init__(self) -> None:
        self.served = 0

    def read(self, size: int = -1) -> bytes:
        self.served += size
        return b"%" * size


@pytest.mark.parametrize(
    ("data", "error"),
    [
        (b"", EmptyFile),
        (b"just some text", NotAPdf),
        (b"PK\x03\x04 not a pdf %%EOF", NotAPdf),
        (fx.pdf()[:60], NotAPdf),  # truncated: no %%EOF
        (b" " * 1100 + fx.pdf(), NotAPdf),  # header too far in
    ],
)
def test_byte_rejections_leave_the_job_untouched(
    tmp_path: Path, data: bytes, error: type[Exception]
) -> None:
    store, audit, config = fx.workspace(tmp_path)
    job = fx.new_job(store)
    with pytest.raises(error):
        ingest(store, job, data, config)
    assert store.get_job(job).state is JobState.CREATED
    assert fx.job_files(tmp_path, job) == []
    events = fx.rejections(audit)
    assert len(events) == 1 and set(events[0]) <= {"reason", "input_sha256"}
    store.reconcile()  # rejection events do not disturb reconciliation


@pytest.mark.parametrize("delta", [-1, 0, 1])
def test_size_limit_boundaries(tmp_path: Path, delta: int) -> None:
    store, _, _ = fx.workspace(tmp_path)
    data = fx.pdf()
    config = fx.make_config(tmp_path, limits=IngestLimits(max_bytes=len(data) - delta))
    job = fx.new_job(store)
    if delta > 0:
        with pytest.raises(FileTooLarge):
            ingest(store, job, data, config)
    else:
        assert ingest(store, job, data, config).size_bytes == len(data)


def test_limit_stops_endless_stream(tmp_path: Path) -> None:
    store, _, _ = fx.workspace(tmp_path)
    config = fx.make_config(tmp_path, limits=IngestLimits(max_bytes=3 * service.CHUNK))
    job, source = fx.new_job(store), Endless()
    with pytest.raises(FileTooLarge):
        ingest_pdf(store, job, source, config=config)  # type: ignore[arg-type]
    assert source.served <= 4 * service.CHUNK
    assert fx.job_files(tmp_path, job) == []


@pytest.mark.parametrize("pages", [2, 3, 4])
def test_page_limit_boundaries(tmp_path: Path, pages: int) -> None:
    store, _, _ = fx.workspace(tmp_path)
    config = fx.make_config(tmp_path, limits=IngestLimits(max_pages=3))
    job = fx.new_job(store)
    if pages > 3:
        with pytest.raises(PageLimitExceeded):
            ingest(store, job, fx.pdf(pages), config)
    else:
        assert ingest(store, job, fx.pdf(pages), config).page_count == pages


HOSTILE_NAMES = [
    "",
    "../x.pdf",
    "..",
    "a/b.pdf",
    "a\\b.pdf",
    "/etc/passwd.pdf",
    "C:x.pdf",
    "\\\\server\\share.pdf",
    "file.pdf:stream",
    " lead.pdf",
    "trail.pdf ",
    "trail.pdf.",
    ".hidden.pdf",
    "nul\x00.pdf",
    "ctl\n.pdf",
    "rtl\u202e.pdf",
    "CON.pdf",
    "con.tar.pdf",
    "Aux .pdf",
    "lpt9.PDF",
    "com\u00b9.pdf",
    "x" * 252 + ".pdf",
    "statement.exe",
    "statement.pdf.exe",
]


@pytest.mark.parametrize("name", HOSTILE_NAMES)
def test_hostile_upload_names(tmp_path: Path, name: str) -> None:
    store, _, config = fx.workspace(tmp_path)
    job = fx.new_job(store)
    with pytest.raises(InvalidUploadName) as caught:
        ingest(store, job, fx.pdf(), config, upload_name=name)
    assert str(caught.value) == InvalidUploadName.message
    assert not (tmp_path / "jobs").exists()


@pytest.mark.parametrize("name", ["a.pdf", "Acme Traders FY24.PDF", "रिपोर्ट.pdf", "console.pdf"])
def test_acceptable_upload_names(name: str) -> None:
    validate_upload_name(name)


def test_unknown_job_and_bad_actor_write_nothing(tmp_path: Path) -> None:
    store, audit, config = fx.workspace(tmp_path)
    before = (tmp_path / "audit.log").exists()
    with pytest.raises(JobNotFound):
        ingest(store, "j" + "0" * 31, b"", config)
    job = fx.new_job(store)
    count = audit.iter_entries().entries
    with pytest.raises(ValueError, match="actor"):
        ingest(store, job, fx.pdf(), config, actor="mallory")
    assert audit.iter_entries().entries == count
    assert not before and not (tmp_path / "jobs").exists()


# ------------------------------------------------------------------ repeats and states


def test_repeat_is_idempotent_and_different_bytes_are_refused(tmp_path: Path) -> None:
    store, audit, config = fx.workspace(tmp_path)
    job = fx.new_job(store)
    first = ingest(store, job, fx.pdf(1), config)
    events = len(audit.iter_entries().entries)
    assert ingest(store, job, fx.pdf(1), config) == first
    assert len(audit.iter_entries().entries) == events
    with pytest.raises(AlreadyIngested):
        ingest(store, job, fx.pdf(2), config)
    assert fx.job_files(tmp_path, job) == [f"input/{first.input_sha256}.pdf"]
    assert store.get_input(job) == first


def test_repeat_after_later_stages_still_returns_the_input(tmp_path: Path) -> None:
    store, _, config = fx.workspace(tmp_path)
    job = fx.new_job(store)
    first = ingest(store, job, fx.pdf(), config)
    store.advance_stage(job, Stage.EXTRACT, key="x1", actor="worker")
    assert ingest(store, job, fx.pdf(), config) == first


def test_jobs_that_cannot_take_an_input(tmp_path: Path) -> None:
    store, _, config = fx.workspace(tmp_path)
    cancelled = fx.new_job(store, "a")
    store.cancel_job(cancelled, key="c", reason=JobReason.CANCELLED_BY_OWNER, actor="owner")
    advanced = fx.new_job(store, "b")
    store.advance_stage(advanced, Stage.INGEST, key="i", actor="worker")  # dummy pipeline path
    for job in (cancelled, advanced):
        with pytest.raises(JobNotIngestable):
            ingest(store, job, fx.pdf(), config)
    assert not (tmp_path / "jobs").exists()


def test_republishes_a_lost_or_damaged_staged_file(tmp_path: Path) -> None:
    store, _, config = fx.workspace(tmp_path)
    job = fx.new_job(store)
    view = ingest(store, job, fx.pdf(), config)
    path = tmp_path / "jobs" / job / "input" / f"{view.input_sha256}.pdf"
    for damage in (path.unlink, lambda: path.write_bytes(b"changed")):
        damage()
        with pytest.raises(service.IngestStorageError):
            verify_staged_input(config, view)
        with pytest.raises(InputUnavailable):
            store.get_input(job)
        assert ingest(store, job, fx.pdf(), config) == view
        verify_staged_input(config, view)
        assert store.get_input(job) == view


@pytest.mark.parametrize("damage", ["missing", "same_size", "longer", "symlink", "hardlink"])
def test_get_input_refuses_a_missing_or_tampered_file(tmp_path: Path, damage: str) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    store, audit, config = fx.workspace(root)
    job, data = fx.new_job(store), fx.pdf()
    view = ingest(store, job, data, config)
    path = root / "jobs" / job / "input" / f"{view.input_sha256}.pdf"
    outside = tmp_path / "copy.pdf"
    outside.write_bytes(data)  # right bytes, wrong kind of directory entry
    if damage == "same_size":
        path.write_bytes(data[:-1] + b"!")
    elif damage == "longer":
        path.write_bytes(data + b"!")
    else:
        path.unlink()
        if damage == "symlink":
            path.symlink_to(outside)
        elif damage == "hardlink":
            os.link(outside, path)
    before = (root / "audit.log").read_bytes()
    with pytest.raises(InputUnavailable) as caught:
        store.get_input(job)
    assert str(root) not in str(caught.value) and view.input_sha256 not in str(caught.value)
    assert (root / "audit.log").read_bytes() == before


def test_config_for_another_workspace_is_refused_before_anything_is_written(
    tmp_path: Path,
) -> None:
    one, two = tmp_path / "one", tmp_path / "two"
    one.mkdir()
    two.mkdir()
    store, audit, _ = fx.workspace(one)
    job = fx.new_job(store)
    before = len(audit.iter_entries().entries)
    with pytest.raises(service.InvalidIngestConfig):
        ingest(store, job, fx.pdf(), fx.make_config(two))
    assert list(two.iterdir()) == [] and not (one / "jobs").exists()
    assert len(audit.iter_entries().entries) == before


def test_source_errors_are_typed_and_name_no_path(tmp_path: Path) -> None:
    class Broken(io.RawIOBase):
        def read(self, size: int = -1) -> bytes:
            raise OSError(5, "input/output error", "/secret/Acme Traders.pdf")

    store, audit, config = fx.workspace(tmp_path)
    job = fx.new_job(store)
    with pytest.raises(service.IngestStorageError) as caught:
        ingest_pdf(store, job, Broken(), config=config)  # type: ignore[arg-type]
    assert "Acme" not in str(caught.value) and caught.value.__suppress_context__
    assert fx.rejections(audit) == []  # a storage fault is not a rejected input
    assert fx.job_files(tmp_path, job) == []


# ------------------------------------------------------------------ passwords


@pytest.mark.parametrize("algorithm", fx.ALGORITHMS)
def test_encrypted_inputs(tmp_path: Path, algorithm: str) -> None:
    store, _, config = fx.workspace(tmp_path)
    job, data = fx.new_job(store), fx.encrypted_pdf(algorithm)
    with pytest.raises(PasswordRequired):
        ingest(store, job, data, config)
    with pytest.raises(WrongPassword):
        ingest(store, job, data, config, password=PdfPassword("nope"))
    assert store.get_job(job).state is JobState.CREATED and fx.job_files(tmp_path, job) == []
    view = ingest(store, job, data, config, password=PdfPassword(fx.USER_PHRASE))
    assert (view.encrypted, view.encryption, view.page_count) == (True, fx.LABELS[algorithm], 2)
    staged = tmp_path / "jobs" / job / "input" / f"{view.input_sha256}.pdf"
    assert staged.read_bytes() == data  # never a decrypted copy


def test_wrong_passwords_store_no_counter(tmp_path: Path) -> None:
    store, _, config = fx.workspace(tmp_path)
    job, data = fx.new_job(store), fx.encrypted_pdf("AES-256")
    for _ in range(10):
        with pytest.raises(WrongPassword):
            ingest(store, job, data, config, password=PdfPassword("nope"))
    assert store.get_job(job).transitions == 1


def test_password_object_hides_and_clears(tmp_path: Path) -> None:
    secret = PdfPassword(fx.USER_PHRASE)
    buffer = secret.reveal()
    assert fx.USER_PHRASE not in f"{secret!r} {secret}"
    for attempt in (pickle.dumps, copy.copy, copy.deepcopy):
        with pytest.raises(TypeError):
            attempt(secret)
    secret.clear()
    assert bytes(buffer) == bytes(len(fx.USER_PHRASE))
    with pytest.raises(ValueError, match="cleared"):
        secret.reveal()
    store, _, config = fx.workspace(tmp_path)
    used = PdfPassword(fx.USER_PHRASE)
    ingest(store, fx.new_job(store), fx.encrypted_pdf("AES-128"), config, password=used)
    with pytest.raises(ValueError, match="cleared"):
        used.reveal()


def test_no_password_or_filename_in_any_artefact(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    caplog.set_level(logging.DEBUG)
    calls: list[tuple[object, object]] = []
    real = probe_module.subprocess.Popen

    def spy(args: list[str], **kwargs: object) -> object:
        calls.append((args, kwargs["env"]))
        return real(args, **kwargs)  # type: ignore[call-overload]

    monkeypatch.setattr(probe_module.subprocess, "Popen", spy)
    store, _, config = fx.workspace(tmp_path)
    job, name = fx.new_job(store), "Acme Traders canary FY24.pdf"
    data = fx.encrypted_pdf("AES-256")
    with pytest.raises(WrongPassword) as caught:
        ingest(store, job, data, config, password=PdfPassword("wrong-canary"), upload_name=name)
    ingest(store, job, data, config, password=PdfPassword(fx.USER_PHRASE), upload_name=name)
    haystack = [
        caplog.text.encode(),
        repr(calls).encode(),
        f"{caught.value!r} {caught.value}".encode(),
    ]
    haystack += [p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()]
    haystack += [str(p).encode() for p in tmp_path.rglob("*")]
    for canary in (fx.USER_PHRASE, "wrong-canary", "Acme Traders", "canary FY24"):
        for blob in haystack:
            assert canary.encode() not in blob, canary
    assert len(calls) == 2


# ------------------------------------------------------------------ configuration and API shape


@pytest.mark.parametrize(
    "changes",
    [
        {"max_bytes": 250 * 1024 * 1024 + 1},
        {"max_pages": 1001},
        {"max_objects": 200_001},
        {"max_depth": 33},
        {"probe_timeout_s": 21},
        {"probe_memory_bytes": 512 * 1024 * 1024 + 1},
        {"max_bytes": 0},
        {"max_pages": -1},
        {"max_pages": True},
        {"probe_timeout_s": float("nan")},
    ],
)
def test_limits_cannot_exceed_ceilings(changes: dict[str, float]) -> None:
    with pytest.raises(InvalidIngestConfig):
        IngestLimits(**changes)  # type: ignore[arg-type]


def test_limits_are_frozen_and_may_be_lowered() -> None:
    limits = IngestLimits(max_pages=1, max_depth=1, probe_timeout_s=0.5)
    with pytest.raises(AttributeError):
        limits.max_pages = 9  # type: ignore[misc]


@pytest.mark.parametrize(
    "changes",
    [
        {"max_total_bytes": 20 * 1024**3 + 1},
        {"max_pending": 1001},
        {"max_pending": 0},
        {"abandoned_after_s": -1},
    ],
)
def test_inbox_policy_is_validated(changes: dict[str, int]) -> None:
    with pytest.raises(InvalidIngestConfig):
        fx.policy(**changes)
    with pytest.raises(InvalidIngestConfig):
        InboxPolicy(1, 1, 1, 1, on_full="EVICT_OLDEST")


def test_workspace_root_rules(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "ws").mkdir()
    long = tmp_path / ("d" * 160)
    long.mkdir()
    (tmp_path / "file").write_text("x")
    for bad in (tmp_path / "missing", link, repo, repo / "ws", long, tmp_path / "file"):
        with pytest.raises(InvalidIngestConfig):
            IngestConfig(bad, fx.policy())
    assert not (tmp_path / "missing").exists()


def test_public_api_takes_no_path_or_location() -> None:
    functions = [service.ingest_pdf, service.verify_staged_input, JobStore.ingest_job]
    functions += [JobStore.get_input] + [getattr(inbox, n) for n in inbox.__all__ if "_" in n]
    for function in functions:
        for parameter in inspect.signature(function).parameters.values():
            assert "Path" not in str(parameter.annotation), function.__name__
            assert parameter.name not in ("path", "filename", "file_name", "location")


def test_ingest_imports_no_tests_eval_or_network_module() -> None:
    banned = {"tests", "eval", "socket", "ssl", "http", "urllib", "asyncio", "ftplib", "smtplib"}
    for path in CORE_INGEST.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text("utf-8"))):
            names = (
                [a.name for a in node.names]
                if isinstance(node, ast.Import)
                else [node.module or ""]
                if isinstance(node, ast.ImportFrom)
                else []
            )
            assert not banned & {n.split(".")[0] for n in names}, path.name
        assert "job.transition.approved" not in path.read_text("utf-8")
