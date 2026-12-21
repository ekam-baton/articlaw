from __future__ import annotations

import hashlib
import json
import os
import stat
import sys
import threading
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from core import audit
from core.audit import (
    GENESIS_HASH,
    MAX_LINE_BYTES,
    AuditCorruptError,
    AuditLog,
    AuditSchemaError,
    HeadExport,
    VerifyFailure,
    canonical_bytes,
    verify_chain,
)

H = "a" * 64
posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX file semantics")


class Clock:
    """Deterministic UTC clock: one microsecond per call."""

    def __init__(self) -> None:
        self.now = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)

    def __call__(self) -> datetime:
        self.now += timedelta(microseconds=1)
        return self.now


def make_log(tmp_path: Path, count: int = 0) -> AuditLog:
    log = AuditLog(tmp_path / "audit.jsonl", clock=Clock())
    for n in range(count):
        log.append({"actor": "system", "action": "job.step", "job_id": f"job-{n}"})
    return log


def lines(log: AuditLog) -> list[bytes]:
    return log.path.read_bytes().splitlines(keepends=True)


def write(log: AuditLog, data: list[bytes]) -> None:
    log.path.write_bytes(b"".join(data))


def rehash(raw: dict[str, Any], prev: str) -> dict[str, Any]:
    """What a skilled attacker does: fix prev_hash and entry_hash after editing a field."""
    raw = {**raw, "prev_hash": prev}
    body = {k: v for k, v in raw.items() if k != "entry_hash"}
    raw["entry_hash"] = hashlib.sha256(b"articlaw-audit-v1\n" + canonical_bytes(body)).hexdigest()
    return raw


def as_line(raw: dict[str, Any]) -> bytes:
    return canonical_bytes(raw) + b"\n"


# ------------------------------------------------------------ canonical form: pinned vectors

VECTOR_1 = (
    '{"action":"job.created","actor":"owner","job_id":"job-1","object_hashes":{"input":"'
    + "a" * 64
    + '"},"outcome":null,"override_reason":"manual correction","prev_hash":"'
    + "0" * 64
    + '","seq":0,"ts":"2026-01-02T03:04:05.000006Z"}'
)
VECTOR_1_HASH = "0bf77339caa9b2848705de0c0522812b28505a8782fe937d15cc265a2bcea26b"
VECTOR_2_HASH = "d72e04649e4948d39b08c183667df5099a248ef1b35ed87798695b9321790b66"


def test_canonical_form_and_hash_match_fixed_vectors() -> None:
    entry = audit._make_entry(
        {
            "actor": "owner",
            "action": "job.created",
            "job_id": "job-1",
            "object_hashes": {"input": "a" * 64},
            "override_reason": "manual correction",
            "outcome": None,
        },
        0,
        "2026-01-02T03:04:05.000006Z",
        GENESIS_HASH,
    )
    assert canonical_bytes(entry.body()).decode() == VECTOR_1
    assert entry.entry_hash == VECTOR_1_HASH
    # independent recomputation with only hashlib
    assert hashlib.sha256(b"articlaw-audit-v1\n" + VECTOR_1.encode()).hexdigest() == VECTOR_1_HASH


def test_canonical_form_is_key_order_independent_utf8_and_compact() -> None:
    assert canonical_bytes({"b": 1, "a": 2}) == b'{"a":2,"b":1}'
    assert canonical_bytes({"r": "विफल"}) == '{"r":"विफल"}'.encode()
    with pytest.raises(ValueError):
        canonical_bytes({"x": float("nan")})
    second = audit._make_entry(
        {
            "actor": "system",
            "action": "audit.verify",
            "job_id": None,
            "object_hashes": {"chain_head": VECTOR_1_HASH},
            "override_reason": "विफल जाँच",
            "outcome": "failed",
        },
        1,
        "2026-01-02T03:04:06.000007Z",
        VECTOR_1_HASH,
    )
    assert second.entry_hash == VECTOR_2_HASH


# ------------------------------------------------------------ appending


def test_append_builds_a_linked_chain_that_verifies(tmp_path: Path) -> None:
    log = make_log(tmp_path)
    first = log.append({"actor": "owner", "action": "job.created", "job_id": "job-1"})
    second = log.append(
        {"actor": "system", "action": "job.ingested", "object_hashes": {"input": H}}
    )
    assert (first.seq, second.seq) == (0, 1)
    assert first.prev_hash == GENESIS_HASH and second.prev_hash == first.entry_hash
    assert first.ts == "2026-01-02T03:04:05.000001Z" and second.ts.endswith("000002Z")
    result = log.verify()
    assert result.ok and result.entries == 2 and result.head_hash == second.entry_hash


def test_empty_and_missing_log_verify_as_empty(tmp_path: Path) -> None:
    result = verify_chain(tmp_path / "nope.jsonl")
    assert result.ok and result.entries == 0 and result.head_hash == GENESIS_HASH
    (tmp_path / "empty.jsonl").write_bytes(b"")
    assert verify_chain(tmp_path / "empty.jsonl").ok


def test_stored_lines_are_canonical_and_complete(tmp_path: Path) -> None:
    log = make_log(tmp_path, 3)
    for raw in lines(log):
        assert raw.endswith(b"\n") and len(raw) <= MAX_LINE_BYTES
        parsed = json.loads(raw)
        assert raw == canonical_bytes(parsed) + b"\n"
        assert set(parsed) == audit._STORED_FIELDS


def test_every_append_fsyncs_the_log_file_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    synced: list[bool] = []
    real = os.fsync

    def spy(fd: int) -> None:
        synced.append(stat.S_ISREG(os.fstat(fd).st_mode))  # True for the log, False for a directory
        real(fd)

    monkeypatch.setattr(os, "fsync", spy)
    log = make_log(tmp_path)
    log.append({"actor": "owner", "action": "job.created"})
    synced.clear()  # creation also syncs the directory; later appends must still sync the file
    log.append({"actor": "owner", "action": "job.created"})
    assert synced == [True]
    assert len(lines(log)) == 2


def test_reserved_chain_fields_have_their_own_error(tmp_path: Path) -> None:
    for name in ("seq", "ts", "prev_hash", "entry_hash"):
        with pytest.raises(AuditSchemaError, match="chain manages"):
            make_log(tmp_path).append({"actor": "owner", "action": "job.created", name: 1})


@posix_only
def test_file_is_created_with_owner_only_permissions(tmp_path: Path) -> None:
    log = make_log(tmp_path, 1)
    assert stat.S_IMODE(log.path.stat().st_mode) == 0o600


@posix_only
def test_symbolic_link_and_non_regular_paths_are_refused(tmp_path: Path) -> None:
    target = tmp_path / "elsewhere.jsonl"
    target.write_bytes(b"")
    link = tmp_path / "audit.jsonl"
    link.symlink_to(target)
    with pytest.raises(OSError):
        AuditLog(link, clock=Clock()).append({"actor": "owner", "action": "job.created"})
    assert target.read_bytes() == b""
    assert verify_chain(link).failure is VerifyFailure.NOT_A_REGULAR_FILE
    fifo_dir = tmp_path / "dir.jsonl"
    fifo_dir.mkdir()
    with pytest.raises(OSError):
        AuditLog(fifo_dir).append({"actor": "owner", "action": "job.created"})


def test_missing_directory_is_an_error_not_a_silent_mkdir(tmp_path: Path) -> None:
    with pytest.raises(AuditCorruptError):
        AuditLog(tmp_path / "no" / "such" / "audit.jsonl").append(
            {"actor": "owner", "action": "job.created"}
        )
    assert not (tmp_path / "no").exists()


def test_concurrent_appends_from_threads_keep_one_valid_chain(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    errors: list[BaseException] = []

    def worker(n: int) -> None:
        try:
            handle = AuditLog(path)  # separate handles, as separate processes would have
            for i in range(25):
                handle.append({"actor": "worker", "action": "job.step", "job_id": f"t{n}-{i}"})
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors
    result = verify_chain(path)
    assert result.ok and result.entries == 200


@posix_only
def test_concurrent_appends_from_processes_keep_one_valid_chain(tmp_path: Path) -> None:
    import multiprocessing

    path = tmp_path / "audit.jsonl"
    ctx = multiprocessing.get_context("fork")
    procs = [ctx.Process(target=_proc_worker, args=(str(path), n)) for n in range(4)]
    for proc in procs:
        proc.start()
    for proc in procs:
        proc.join(60)
        assert proc.exitcode == 0
    result = verify_chain(path)
    assert result.ok and result.entries == 100


def _proc_worker(path: str, n: int) -> None:
    handle = AuditLog(path)
    for i in range(25):
        handle.append({"actor": "worker", "action": "job.step", "job_id": f"p{n}-{i}"})


def test_naive_and_non_utc_clocks(tmp_path: Path) -> None:
    naive = AuditLog(tmp_path / "a.jsonl", clock=lambda: datetime(2026, 1, 1))  # noqa: DTZ001
    with pytest.raises(AuditSchemaError):
        naive.append({"actor": "owner", "action": "job.created"})
    ist = timezone(timedelta(hours=5, minutes=30))
    shifted = AuditLog(tmp_path / "b.jsonl", clock=lambda: datetime(2026, 1, 1, 5, 30, tzinfo=ist))
    assert (
        shifted.append({"actor": "owner", "action": "job.created"}).ts
        == "2026-01-01T00:00:00.000000Z"
    )
    assert not (tmp_path / "a.jsonl").exists() or (tmp_path / "a.jsonl").read_bytes() == b""


# ------------------------------------------------------------ allowlist and content rules


@pytest.mark.parametrize(
    "extra",
    [
        {"document_text": "x"},
        {"narration": "x"},
        {"details": {"a": 1}},
        {"message": "x"},
        {"password": "x"},
        {"api_token": "x"},
        {"client_secret": "x"},
        {"aadhaar_number": "x"},
        {"PASSWORD": "x"},
        {"pan": "x"},
        {"bot-token": "x"},
        {"private_key": "x"},
        {"seq": 7},
        {"ts": "2026-01-01T00:00:00.000000Z"},
        {"prev_hash": H},
        {"entry_hash": H},
    ],
)
def test_events_reject_fields_outside_the_allowlist(
    tmp_path: Path, extra: dict[str, object]
) -> None:
    log = make_log(tmp_path, 1)
    before = log.path.read_bytes()
    with pytest.raises(AuditSchemaError):
        log.append({"actor": "owner", "action": "job.created", **extra})
    assert log.path.read_bytes() == before  # a rejected event writes nothing


def test_forbidden_and_unknown_names_have_distinct_errors_without_echo(tmp_path: Path) -> None:
    log = make_log(tmp_path)
    with pytest.raises(AuditSchemaError, match="forbidden field name") as forbidden:
        log.append({"actor": "owner", "action": "job.created", "password": "hunter2"})
    with pytest.raises(AuditSchemaError, match="not allowed") as unknown:
        log.append({"actor": "owner", "action": "job.created", "mystery": "hunter2"})
    for info in (forbidden, unknown):
        assert "hunter2" not in str(info.value) and "password" not in str(info.value)
        assert "mystery" not in str(info.value)


@pytest.mark.parametrize(
    "bad_name",
    [
        "password_hash",
        "api_key",
        "tokenhash",
        "pan_card",
        "aadhaar",
        "secret",
        "otp",
        "cvv",
        "session_key",
    ],
)
def test_object_hash_names_must_not_look_sensitive(tmp_path: Path, bad_name: str) -> None:
    with pytest.raises(AuditSchemaError):
        make_log(tmp_path).append(
            {"actor": "owner", "action": "job.created", "object_hashes": {bad_name: H}}
        )


@pytest.mark.parametrize(
    "event",
    [
        {"action": "job.created"},  # no actor
        {"actor": "owner"},  # no action
        {"actor": None, "action": "job.created"},
        {"actor": "Owner", "action": "job.created"},
        {"actor": "own er", "action": "job.created"},
        {"actor": "o" * 33, "action": "job.created"},
        {"actor": "owner", "action": "Job.Created"},
        {"actor": "owner", "action": "job created"},
        {"actor": "owner", "action": "a.b.c.d.e"},
        {"actor": "owner", "action": ""},
        {"actor": "owner", "action": "job.created", "job_id": "../etc"},
        {"actor": "owner", "action": "job.created", "job_id": "a b"},
        {"actor": "owner", "action": "job.created", "job_id": "x" * 65},
        {"actor": "owner", "action": "job.created", "job_id": 7},
        {"actor": "owner", "action": "job.created", "outcome": "maybe"},
        {"actor": "owner", "action": "job.created", "outcome": True},
        {"actor": "owner", "action": "job.created", "object_hashes": {"input": "A" * 64}},
        {"actor": "owner", "action": "job.created", "object_hashes": {"input": "a" * 63}},
        {"actor": "owner", "action": "job.created", "object_hashes": {"input": 5}},
        {"actor": "owner", "action": "job.created", "object_hashes": {"Input": H}},
        {"actor": "owner", "action": "job.created", "object_hashes": [H]},
        {
            "actor": "owner",
            "action": "job.created",
            "object_hashes": {f"h{i}": H for i in range(17)},
        },
        {"actor": "owner", "action": "job.created", "override_reason": ""},
        {"actor": "owner", "action": "job.created", "override_reason": " padded"},
        {"actor": "owner", "action": "job.created", "override_reason": "two\nlines"},
        {"actor": "owner", "action": "job.created", "override_reason": "x" * 201},
        {"actor": "owner", "action": "job.created", "override_reason": 5},
        "not a mapping",
    ],
)
def test_invalid_event_values_are_rejected(tmp_path: Path, event: object) -> None:
    log = make_log(tmp_path)
    with pytest.raises(AuditSchemaError):
        log.append(event)  # type: ignore[arg-type]
    assert not log.path.exists()


@pytest.mark.parametrize(
    "reason",
    [
        "customer account 123456789012",
        "phone 98765 43210 called",
        "aadhaar 1234 5678 9012 seen",
        "PAN ABCDE1234F present",
        "gstin 27ABCDE1234F1Z5 used",
        "ifsc HDFC0001234 given",
        "sent to someone@example.com",
    ],
)
def test_override_reason_screens_identifier_shapes(tmp_path: Path, reason: str) -> None:
    with pytest.raises(AuditSchemaError, match="identifier"):
        make_log(tmp_path).append(
            {"actor": "owner", "action": "job.override", "override_reason": reason}
        )


def test_reasonable_override_reasons_are_accepted(tmp_path: Path) -> None:
    log = make_log(tmp_path)
    for reason in (
        "rounding difference accepted",
        "विफल जाँच के बाद मंजूर",
        "x" * 200,
        "invoice 12 of 2026",
    ):
        log.append({"actor": "owner", "action": "job.override", "override_reason": reason})
    assert log.verify().entries == 4


def test_errors_never_echo_event_values(tmp_path: Path) -> None:
    marker = "CLIENT-MARKER-VALUE"
    cases: list[dict[str, object]] = [
        {"actor": marker, "action": "job.created"},
        {"actor": "owner", "action": marker},
        {"actor": "owner", "action": "job.created", "job_id": marker + "/"},
        {"actor": "owner", "action": "job.created", "override_reason": marker + "\n"},
        {"actor": "owner", "action": "job.created", "object_hashes": {marker: H}},
    ]
    for event in cases:
        with pytest.raises(AuditSchemaError) as info:
            make_log(tmp_path).append(event)
        assert marker not in str(info.value)
    assert not (tmp_path / "audit.jsonl").exists()


def test_event_too_large_is_refused_without_writing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(audit, "MAX_LINE_BYTES", 200)
    log = make_log(tmp_path)
    with pytest.raises(AuditSchemaError):
        log.append({"actor": "owner", "action": "job.created", "override_reason": "x" * 150})
    assert log.path.read_bytes() == b""


def test_largest_legal_event_fits_in_one_line(tmp_path: Path) -> None:
    log = make_log(tmp_path)
    entry = log.append(
        {
            "actor": "a" * 32,
            "action": ".".join(["a" * 12] * 4),
            "job_id": "j" * 64,
            "object_hashes": {f"{'n' * 47}{i:x}": H for i in range(16)},
            "override_reason": "विफल" * 50,
            "outcome": "denied",
        }
    )
    assert len(entry.line()) <= MAX_LINE_BYTES and log.verify().ok


# ------------------------------------------------------------ tamper detection


def test_editing_an_entry_is_detected(tmp_path: Path) -> None:
    log = make_log(tmp_path, 5)
    data = lines(log)
    raw = json.loads(data[2])
    raw["actor"] = "intruder"
    data[2] = as_line(raw)  # edited, hash left stale
    write(log, data)
    result = log.verify()
    assert not result.ok and result.failure is VerifyFailure.HASH_MISMATCH and result.failed_at == 2
    assert result.entries == 2 and result.head_hash == json.loads(data[1])["entry_hash"]


def test_editing_and_fixing_only_that_hash_breaks_the_next_link(tmp_path: Path) -> None:
    log = make_log(tmp_path, 5)
    data = lines(log)
    raw = rehash({**json.loads(data[2]), "actor": "intruder"}, json.loads(data[2])["prev_hash"])
    data[2] = as_line(raw)
    write(log, data)
    result = log.verify()
    assert result.failure is VerifyFailure.BROKEN_LINK and result.failed_at == 3


def test_deleting_a_middle_entry_is_detected(tmp_path: Path) -> None:
    log = make_log(tmp_path, 5)
    data = lines(log)
    del data[2]
    write(log, data)
    result = log.verify()
    assert not result.ok and result.failure is VerifyFailure.BAD_SEQUENCE and result.failed_at == 2


def test_reordering_entries_is_detected(tmp_path: Path) -> None:
    log = make_log(tmp_path, 5)
    data = lines(log)
    data[1], data[3] = data[3], data[1]
    write(log, data)
    result = log.verify()
    assert not result.ok and result.failed_at == 1


def test_duplicating_or_inserting_entries_is_detected(tmp_path: Path) -> None:
    log = make_log(tmp_path, 3)
    data = lines(log)
    write(log, [*data, data[2]])
    assert log.verify().failure is VerifyFailure.BAD_SEQUENCE
    write(log, [data[0], data[0], data[1], data[2]])
    assert not log.verify().ok


def test_deleting_the_first_entry_is_detected(tmp_path: Path) -> None:
    log = make_log(tmp_path, 3)
    write(log, lines(log)[1:])
    result = log.verify()
    assert not result.ok and result.failed_at == 0


def test_truncation_needs_an_external_head_and_is_then_detected(tmp_path: Path) -> None:
    log = make_log(tmp_path, 6)
    exported = log.export_head()
    assert exported.entries == 6
    write(log, lines(log)[:4])  # drop the last two entries
    # Documented limitation: the shortened log is still a valid chain on its own.
    assert log.verify().ok and log.verify().entries == 4
    result = log.verify(exported)
    assert not result.ok and result.failure is VerifyFailure.TRUNCATED
    assert result.entries == 4 and result.failed_at == 4


def test_deleting_the_whole_file_is_detected_with_an_external_head(tmp_path: Path) -> None:
    log = make_log(tmp_path, 3)
    exported = log.export_head()
    log.path.unlink()
    assert verify_chain(log.path).ok  # limitation: nothing to compare against
    assert verify_chain(log.path, exported).failure is VerifyFailure.TRUNCATED


def test_rewritten_history_is_detected_only_with_an_external_head(tmp_path: Path) -> None:
    log = make_log(tmp_path, 5)
    exported = log.export_head()
    data = lines(log)
    # A skilled attacker edits entry 1 and recomputes every later link and hash.
    prev = json.loads(data[1])["prev_hash"]
    forged: list[bytes] = data[:1]
    for index, line in enumerate(data[1:], start=1):
        raw = json.loads(line)
        if index == 1:
            raw["actor"] = "intruder"
        raw = rehash(raw, prev)
        prev = raw["entry_hash"]
        forged.append(as_line(raw))
    write(log, forged)
    assert log.verify().ok  # internally consistent: documented limitation
    result = log.verify(exported)
    assert not result.ok and result.failure is VerifyFailure.HEAD_MISMATCH


def test_a_grown_log_still_matches_an_older_export(tmp_path: Path) -> None:
    log = make_log(tmp_path, 3)
    exported = log.export_head()
    log.append({"actor": "owner", "action": "job.created"})
    assert log.verify(exported).ok
    assert make_log(tmp_path / "..", 0).verify(HeadExport(0, GENESIS_HASH)).ok


def test_export_of_empty_log_and_text_round_trip(tmp_path: Path) -> None:
    log = make_log(tmp_path)
    assert log.export_head() == HeadExport(0, GENESIS_HASH)
    exported = make_log(tmp_path, 2).export_head()
    assert HeadExport.from_text(exported.to_text()) == exported
    for bad in (
        "",
        "head",
        exported.to_text() + "x",
        exported.to_text().replace("entries=2", "entries=02"),
        exported.to_text().upper(),
    ):
        with pytest.raises(AuditSchemaError):
            HeadExport.from_text(bad)


def test_export_refuses_a_log_that_fails_verification(tmp_path: Path) -> None:
    log = make_log(tmp_path, 3)
    data = lines(log)
    data[1] = data[1].replace(b'"job.step"', b'"job.stop"')
    write(log, data)
    with pytest.raises(AuditCorruptError):
        log.export_head()


@pytest.mark.parametrize(
    ("mutate", "failure"),
    [
        (lambda d: [*d, b'{"seq":3'], VerifyFailure.INCOMPLETE_FINAL_LINE),
        (lambda d: [*d[:-1], d[-1][:-1]], VerifyFailure.INCOMPLETE_FINAL_LINE),
        (lambda d: [*d, b"not json\n"], VerifyFailure.MALFORMED_LINE),
        (lambda d: [*d, b"\xff\xfe\n"], VerifyFailure.MALFORMED_LINE),
        (lambda d: [*d, b"\n"], VerifyFailure.MALFORMED_LINE),
        (lambda d: [*d, b"[]\n"], VerifyFailure.SCHEMA_VIOLATION),
        (lambda d: [*d, b"{}\n"], VerifyFailure.SCHEMA_VIOLATION),
        (lambda d: [*d, b"A" * (MAX_LINE_BYTES + 50) + b"\n"], VerifyFailure.LINE_TOO_LONG),
        (lambda d: [*d, b"A" * (MAX_LINE_BYTES + 50)], VerifyFailure.LINE_TOO_LONG),
        (lambda d: [d[0].rstrip(b"\n") + b"\r\n", *d[1:]], VerifyFailure.NON_CANONICAL),
        (lambda d: [b"\xef\xbb\xbf" + d[0], *d[1:]], VerifyFailure.MALFORMED_LINE),
    ],
)
def test_damaged_files_are_reported_precisely(
    mutate: Any, failure: VerifyFailure, tmp_path: Path
) -> None:
    log = make_log(tmp_path, 3)
    write(log, mutate(lines(log)))
    result = log.verify()
    assert not result.ok and result.failure is failure


def test_reformatted_but_equivalent_json_is_non_canonical(tmp_path: Path) -> None:
    log = make_log(tmp_path, 2)
    data = lines(log)
    data[0] = json.dumps(json.loads(data[0]), indent=1).replace("\n", " ").encode() + b"\n"
    write(log, data)
    assert log.verify().failure is VerifyFailure.NON_CANONICAL


def test_extra_fields_duplicate_keys_and_bad_types_in_stored_lines(tmp_path: Path) -> None:
    log = make_log(tmp_path, 2)
    data = lines(log)
    raw = json.loads(data[1])
    cases = {
        "extra field": as_line({**raw, "narration": "x"}),
        "forbidden name": as_line({**raw, "password": "x"}),
        "missing field": as_line({k: v for k, v in raw.items() if k != "outcome"}),
        "bad seq type": as_line({**raw, "seq": "1"}),
        "bool seq": as_line({**raw, "seq": True}),
        "negative seq": as_line({**raw, "seq": -1}),
        "bad timestamp": as_line({**raw, "ts": "2026-01-01"}),
        "bad actor": as_line({**raw, "actor": "Bad Actor"}),
    }
    for label, line in cases.items():
        write(log, [data[0], line])
        assert log.verify().failure is VerifyFailure.SCHEMA_VIOLATION, label
    duplicated = data[1].replace(b'{"action"', b'{"action":"x","action"', 1)
    write(log, [data[0], duplicated])
    assert log.verify().failure is VerifyFailure.MALFORMED_LINE
    nan = data[1].replace(b'"seq":1', b'"seq":NaN')
    write(log, [data[0], nan])
    assert log.verify().failure is VerifyFailure.MALFORMED_LINE


def test_verification_stops_at_the_first_failure_and_reports_progress(tmp_path: Path) -> None:
    log = make_log(tmp_path, 6)
    data = lines(log)
    data[4] = data[4].replace(b"job.step", b"job.xtep")
    write(log, data)
    result = log.verify()
    assert result.failed_at == 4 and result.entries == 4


# ------------------------------------------------------------ appending to a damaged log


def test_append_refuses_an_incomplete_final_line_and_writes_nothing(tmp_path: Path) -> None:
    log = make_log(tmp_path, 2)
    log.path.write_bytes(log.path.read_bytes() + b'{"seq":2,"ts"')
    before = log.path.read_bytes()
    with pytest.raises(AuditCorruptError, match="incomplete"):
        log.append({"actor": "owner", "action": "job.created"})
    assert log.path.read_bytes() == before


def test_append_refuses_a_tampered_last_entry(tmp_path: Path) -> None:
    log = make_log(tmp_path, 3)
    data = lines(log)
    data[-1] = data[-1].replace(b"job.step", b"job.xtep")
    write(log, data)
    with pytest.raises(AuditCorruptError):
        log.append({"actor": "owner", "action": "job.created"})


def test_append_refuses_a_garbage_or_overlong_last_line(tmp_path: Path) -> None:
    log = make_log(tmp_path, 1)
    for tail in (b"garbage\n", b"A" * (MAX_LINE_BYTES * 2) + b"\n"):
        write(log, [*lines(log)[:1], tail])
        with pytest.raises(AuditCorruptError):
            log.append({"actor": "owner", "action": "job.created"})


def test_append_into_a_log_whose_first_line_has_a_bad_sequence_is_refused(tmp_path: Path) -> None:
    log = make_log(tmp_path, 1)
    raw = json.loads(lines(log)[0])
    raw["seq"] = 5
    raw = rehash(raw, GENESIS_HASH)
    write(log, [as_line(raw)])
    with pytest.raises(AuditCorruptError):
        log.append({"actor": "owner", "action": "job.created"})


# ------------------------------------------------------------ the result of verification is audited


def test_each_verification_is_itself_audited(tmp_path: Path) -> None:
    log = make_log(tmp_path, 2)
    head_before = log.verify().head_hash
    result = log.verify_and_record()
    assert result.ok and result.recorded and result.entries == 2
    last = json.loads(lines(log)[-1])
    assert last["action"] == "audit.verify" and last["outcome"] == "ok"
    assert last["object_hashes"] == {"chain_head": head_before} and last["actor"] == "system"
    again = log.verify_and_record(actor="owner")
    assert again.entries == 3 and json.loads(lines(log)[-1])["actor"] == "owner"
    assert log.verify().entries == 4 and log.verify().ok


def test_failed_verification_in_the_middle_is_not_recorded_and_nothing_is_appended(
    tmp_path: Path,
) -> None:
    """Replaces the old 'recorded when the tail is intact' test: that behaviour extended a log
    past damage, which the full-chain append rule forbids (T-004 review finding)."""
    log = make_log(tmp_path, 4)
    data = lines(log)
    data[1] = data[1].replace(b"job.step", b"job.xtep")
    write(log, data)
    before = log.path.read_bytes()
    result = log.verify_and_record()
    assert not result.ok and not result.recorded
    assert result.failure is VerifyFailure.HASH_MISMATCH and result.failed_at == 1
    assert log.path.read_bytes() == before
    assert log.verify().failed_at == 1


def test_failed_verification_with_a_corrupt_tail_reports_not_recorded(tmp_path: Path) -> None:
    log = make_log(tmp_path, 2)
    log.path.write_bytes(log.path.read_bytes() + b"half a line")
    before = log.path.read_bytes()
    result = log.verify_and_record()
    assert not result.ok and not result.recorded
    assert result.failure is VerifyFailure.INCOMPLETE_FINAL_LINE
    assert log.path.read_bytes() == before  # nothing was altered while reporting


def test_truncation_found_at_launch_is_recorded(tmp_path: Path) -> None:
    log = make_log(tmp_path, 5)
    exported = log.export_head()
    write(log, lines(log)[:3])
    result = log.verify_and_record(exported)
    assert result.failure is VerifyFailure.TRUNCATED and result.recorded
    assert json.loads(lines(log)[-1])["outcome"] == "failed"


# ------------------------------------------------------------ module hygiene


def test_nothing_is_logged_or_printed_and_no_network_is_imported() -> None:
    source = Path(audit.__file__).read_text(encoding="utf-8")
    for banned in (
        "print(",
        "logging",
        "import socket",
        "import requests",
        "urllib",
        "http.client",
    ):
        assert banned not in source
    assert "float(" not in source


def test_public_exports_exist() -> None:
    for name in audit.__all__:
        assert hasattr(audit, name), name


# ------------------------------------------------------------ full-chain verification before append
# Regression tests for the independent review finding: append used to check only the final entry,
# so damage anywhere earlier did not stop new entries being added.

EVENT = {"actor": "owner", "action": "job.created"}


def refuse_and_assert_unchanged(log: AuditLog) -> None:
    before = log.path.read_bytes()
    with pytest.raises(AuditCorruptError, match="refusing to append"):
        log.append(EVENT)
    assert log.path.read_bytes() == before  # not one byte was added
    assert log.path.stat().st_size == len(before)


def test_corruption_of_the_first_entry_blocks_append_while_the_last_is_intact(
    tmp_path: Path,
) -> None:
    log = make_log(tmp_path, 4)
    data = lines(log)
    data[0] = data[0].replace(b"job.step", b"job.xtep")
    write(log, data)
    assert log.verify().failed_at == 0
    refuse_and_assert_unchanged(log)


def test_corruption_of_a_middle_entry_blocks_append_while_the_last_is_intact(
    tmp_path: Path,
) -> None:
    log = make_log(tmp_path, 6)
    data = lines(log)
    data[3] = data[3].replace(b"job.step", b"job.xtep")
    write(log, data)
    last_before = lines(log)[-1]
    assert audit.verify_chain(log.path).failed_at == 3
    # the final entry is byte-for-byte valid on its own; only the history before it is damaged
    assert lines(log)[-1] == last_before
    refuse_and_assert_unchanged(log)


def test_a_broken_predecessor_hash_in_the_middle_blocks_append(tmp_path: Path) -> None:
    log = make_log(tmp_path, 5)
    data = lines(log)
    raw = json.loads(data[2])
    raw["prev_hash"] = "f" * 64  # wrong link, but the entry is re-hashed so it is self-consistent
    raw = rehash(raw, "f" * 64)
    data[2] = as_line(raw)
    write(log, data)
    assert log.verify().failure is VerifyFailure.BROKEN_LINK
    refuse_and_assert_unchanged(log)


def test_a_wrong_genesis_link_blocks_append(tmp_path: Path) -> None:
    log = make_log(tmp_path, 3)
    data = lines(log)
    raw = rehash(json.loads(data[0]), "a" * 64)
    data[0] = as_line(raw)
    write(log, data)
    assert log.verify().failure is VerifyFailure.BROKEN_LINK
    refuse_and_assert_unchanged(log)


def test_a_deleted_middle_entry_blocks_append(tmp_path: Path) -> None:
    log = make_log(tmp_path, 5)
    data = lines(log)
    del data[2]
    write(log, data)
    refuse_and_assert_unchanged(log)


def test_reordered_entries_block_append(tmp_path: Path) -> None:
    log = make_log(tmp_path, 5)
    data = lines(log)
    data[1], data[2] = data[2], data[1]
    write(log, data)
    refuse_and_assert_unchanged(log)


def test_a_malformed_or_non_canonical_middle_line_blocks_append(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    pretty = json.dumps(json.loads(lines(make_log(tmp_path / "src", 1))[0]), indent=1).encode()
    for index, bad in enumerate((b"not json\n", b'{"seq": 1}\n', pretty + b"\n")):
        (tmp_path / f"case{index}").mkdir()
        log = make_log(tmp_path / f"case{index}", 3)
        data = lines(log)
        data[1] = bad
        write(log, data)
        refuse_and_assert_unchanged(log)


def test_the_refusal_is_explicit_and_names_no_content(tmp_path: Path) -> None:
    log = make_log(tmp_path, 3)
    data = lines(log)
    data[1] = data[1].replace(b"job.step", b"job.xtep")
    write(log, data)
    with pytest.raises(AuditCorruptError) as info:
        log.append(EVENT)
    message = str(info.value)
    assert "hash mismatch" in message and "entry 1" in message
    assert "not repaired" in message
    assert "job.xtep" not in message


def test_a_failed_append_does_not_repair_or_reset_the_log(tmp_path: Path) -> None:
    log = make_log(tmp_path, 3)
    data = lines(log)
    data[1] = data[1].replace(b"job.step", b"job.xtep")
    write(log, data)
    before = log.path.read_bytes()
    for _ in range(3):
        with pytest.raises(AuditCorruptError):
            log.append(EVENT)
    assert log.path.read_bytes() == before
    assert log.verify().failed_at == 1


def test_a_valid_chain_still_accepts_new_entries_and_stays_valid(tmp_path: Path) -> None:
    log = make_log(tmp_path, 5)
    for _ in range(3):
        log.append(EVENT)
    result = log.verify()
    assert result.ok and result.entries == 8
    assert json.loads(lines(log)[-1])["seq"] == 7


def test_an_empty_existing_file_accepts_the_first_entry(tmp_path: Path) -> None:
    log = AuditLog(tmp_path / "audit.jsonl")
    log.path.write_bytes(b"")
    entry = log.append(EVENT)
    assert entry.seq == 0 and entry.prev_hash == GENESIS_HASH


def test_append_verifies_the_whole_file_on_every_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = make_log(tmp_path, 3)
    seen: list[int] = []
    real = audit._verify_fd

    def spy(fd: int, expected: object) -> audit.VerifyResult:
        result = real(fd, expected)  # type: ignore[arg-type]
        seen.append(result.entries)
        return result

    monkeypatch.setattr(audit, "_verify_fd", spy)
    log.append(EVENT)
    log.append(EVENT)
    assert seen == [3, 4]  # every call re-read every existing entry


def test_verify_and_record_never_extends_a_damaged_chain(tmp_path: Path) -> None:
    log = make_log(tmp_path, 4)
    data = lines(log)
    data[0] = data[0].replace(b"job.step", b"job.xtep")
    write(log, data)
    before = log.path.read_bytes()
    result = log.verify_and_record()
    assert not result.ok and not result.recorded and result.failed_at == 0
    assert log.path.read_bytes() == before


def test_verify_and_record_still_records_truncation_against_an_exported_head(
    tmp_path: Path,
) -> None:
    log = make_log(tmp_path, 5)
    exported = log.export_head()
    write(log, lines(log)[:3])
    result = log.verify_and_record(exported)
    assert result.failure is VerifyFailure.TRUNCATED and result.recorded
    assert log.verify().ok and log.verify().entries == 4  # intact chain, so it was extended


def test_verify_and_record_and_append_do_not_deadlock_or_fork_under_threads(
    tmp_path: Path,
) -> None:
    log = make_log(tmp_path, 2)
    errors: list[BaseException] = []

    def worker(n: int) -> None:
        try:
            for _ in range(10):
                if n % 2:
                    log.verify_and_record()
                else:
                    log.append(EVENT)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert not any(t.is_alive() for t in threads), "deadlock"
    assert errors == []
    result = log.verify()
    assert result.ok and result.entries == 2 + 60


def test_a_concurrent_corruption_between_calls_is_caught_by_the_next_append(
    tmp_path: Path,
) -> None:
    log = make_log(tmp_path, 3)
    log.append(EVENT)  # fine
    data = lines(log)
    data[1] = data[1].replace(b"job.step", b"job.xtep")
    write(log, data)
    refuse_and_assert_unchanged(log)


def test_verify_and_record_fsyncs_the_log_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = make_log(tmp_path, 2)
    synced: list[bool] = []
    real = os.fsync

    def spy(fd: int) -> None:
        synced.append(stat.S_ISREG(os.fstat(fd).st_mode))
        real(fd)

    monkeypatch.setattr(os, "fsync", spy)
    assert log.verify_and_record().recorded
    assert synced == [True]


def test_verify_and_record_records_a_head_mismatch_on_an_intact_chain(tmp_path: Path) -> None:
    log = make_log(tmp_path, 3)
    exported = log.export_head()
    other = AuditLog(tmp_path / "other.jsonl", clock=Clock())
    for n in range(3):  # same entry count, different history
        other.append({"actor": "system", "action": "job.other", "job_id": f"x-{n}"})
    log.path.write_bytes(other.path.read_bytes())
    result = log.verify_and_record(exported)
    assert result.failure is VerifyFailure.HEAD_MISMATCH and result.recorded
    assert json.loads(lines(log)[-1])["outcome"] == "failed"
    assert log.verify().ok


# --------------------------------------------- read-only verification, head export, launch


def test_verification_is_read_only_and_never_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = make_log(tmp_path, 3)
    before = log.path.read_bytes()
    stamp = log.path.stat().st_mtime_ns
    opened: list[int] = []
    real_open, real_write = os.open, os.write

    def spy_open(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        opened.append(flags)
        return real_open(path, flags, *args, **kwargs)

    def no_write(*args: Any, **kwargs: Any) -> int:
        raise AssertionError("verification must not write")

    monkeypatch.setattr(os, "open", spy_open)
    monkeypatch.setattr(os, "write", no_write)
    assert log.verify().ok
    assert audit.verify_chain(log.path).ok
    assert log.export_head().entries == 3
    monkeypatch.setattr(os, "write", real_write)
    wr = os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_TRUNC
    assert opened and all(flags & wr == 0 for flags in opened)
    assert log.path.read_bytes() == before and log.path.stat().st_mtime_ns == stamp


def test_verifying_a_missing_log_does_not_create_it(tmp_path: Path) -> None:
    log = AuditLog(tmp_path / "audit.jsonl")
    assert log.verify().ok
    assert not log.path.exists()


def test_verification_never_appends_even_when_the_chain_is_damaged(tmp_path: Path) -> None:
    log = make_log(tmp_path, 3)
    data = lines(log)
    data[1] = data[1].replace(b"job.step", b"job.xtep")
    write(log, data)
    before = log.path.read_bytes()
    assert not log.verify().ok and not audit.verify_chain(log.path).ok
    assert log.path.read_bytes() == before


def test_verify_and_record_is_not_recursive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It verifies and appends in one locked pass; it never calls verify() or append()."""
    log = make_log(tmp_path, 2)

    def boom(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("recursive call")

    monkeypatch.setattr(AuditLog, "append", boom)
    monkeypatch.setattr(AuditLog, "verify", boom)
    monkeypatch.setattr(audit, "verify_chain", boom)
    assert log.verify_and_record().recorded


def test_head_export_file_round_trips_and_is_private(tmp_path: Path) -> None:
    log = make_log(tmp_path, 4)
    head = log.export_head()
    target = tmp_path / "head.txt"
    audit.write_head_export(head, target)
    assert audit.read_head_export(target) == head
    assert target.read_text(encoding="ascii") == head.to_text()
    assert not (tmp_path / "head.txt.tmp").exists()
    if sys.platform != "win32":
        assert stat.S_IMODE(target.stat().st_mode) == 0o600
    newer = log.append({"actor": "owner", "action": "job.created"})
    audit.write_head_export(log.export_head(), target)  # replaced atomically
    assert audit.read_head_export(target).head_hash == newer.entry_hash


@posix_only
def test_head_export_refuses_a_symlink_destination_and_a_missing_directory(
    tmp_path: Path,
) -> None:
    head = make_log(tmp_path, 1).export_head()
    other = tmp_path / "other.txt"
    other.write_text("keep me")
    link = tmp_path / "head.txt"
    link.symlink_to(other)
    with pytest.raises(AuditCorruptError):
        audit.write_head_export(head, link)
    assert other.read_text() == "keep me"
    with pytest.raises(AuditCorruptError):
        audit.write_head_export(head, tmp_path / "nope" / "head.txt")


def test_reading_an_invalid_head_export_is_refused(tmp_path: Path) -> None:
    for index, content in enumerate(
        (
            b"",
            b"junk",
            b"articlaw-audit-head-v1 entries=1 head=" + b"g" * 64,
            b"x" * 1000,
            "é".encode(),
        )
    ):
        path = tmp_path / f"h{index}.txt"
        path.write_bytes(content)
        with pytest.raises(AuditSchemaError):
            audit.read_head_export(path)


def test_truncation_is_detected_against_a_stored_head_file_and_not_without_one(
    tmp_path: Path,
) -> None:
    log = make_log(tmp_path, 5)
    head_file = tmp_path / "head.txt"
    audit.write_head_export(log.export_head(), head_file)
    write(log, lines(log)[:3])  # the last two entries are deleted
    assert audit.verify_chain(log.path).ok  # a chain alone cannot see this
    assert audit.verify_chain(log.path, audit.read_head_export(head_file)).failure is (
        VerifyFailure.TRUNCATED
    )


@posix_only
def test_a_log_created_with_broad_permissions_is_tightened_on_append(tmp_path: Path) -> None:
    log = make_log(tmp_path, 1)
    log.path.chmod(0o644)
    log.append({"actor": "owner", "action": "job.created"})
    assert stat.S_IMODE(log.path.stat().st_mode) == 0o600


def test_launch_check_on_a_new_install_is_ok_and_warns_that_no_head_was_checked(
    tmp_path: Path,
) -> None:
    log = AuditLog(tmp_path / "audit.jsonl", clock=Clock())
    check = audit.launch_check(log, tmp_path / "head.txt")
    assert check.ok and check.recorded and not check.head_checked
    assert json.loads(lines(log)[-1])["action"] == "audit.verify"


def test_launch_check_compares_with_the_stored_head_and_audits_the_result(
    tmp_path: Path,
) -> None:
    log = make_log(tmp_path, 3)
    head_file = tmp_path / "head.txt"
    audit.write_head_export(log.export_head(), head_file)
    check = audit.launch_check(log, head_file, actor="owner")
    assert check.ok and check.head_checked and check.recorded
    last = json.loads(lines(log)[-1])
    assert last["action"] == "audit.verify" and last["actor"] == "owner"
    assert last["outcome"] == "ok" and audit.verify_chain(log.path).ok


def test_launch_check_reports_truncation_and_records_it_because_the_chain_is_intact(
    tmp_path: Path,
) -> None:
    log = make_log(tmp_path, 5)
    head_file = tmp_path / "head.txt"
    audit.write_head_export(log.export_head(), head_file)
    write(log, lines(log)[:3])
    check = audit.launch_check(log, head_file)
    assert not check.ok and check.head_checked and check.recorded
    assert check.result.failure is VerifyFailure.TRUNCATED
    assert json.loads(lines(log)[-1])["outcome"] == "failed"


def test_launch_check_on_a_compromised_chain_fails_and_writes_nothing(tmp_path: Path) -> None:
    log = make_log(tmp_path, 4)
    data = lines(log)
    data[1] = data[1].replace(b"job.step", b"job.xtep")
    write(log, data)
    before = log.path.read_bytes()
    check = audit.launch_check(log)
    assert not check.ok and not check.recorded
    assert check.result.failure is VerifyFailure.HASH_MISMATCH
    assert log.path.read_bytes() == before


def test_launch_check_treats_an_unreadable_head_file_as_a_failure_not_as_no_head(
    tmp_path: Path,
) -> None:
    log = make_log(tmp_path, 2)
    head_file = tmp_path / "head.txt"
    head_file.write_bytes(b"garbage")
    before = log.path.read_bytes()
    check = audit.launch_check(log, head_file)
    assert not check.ok and not check.head_checked and not check.recorded
    assert log.path.read_bytes() == before


def test_iter_entries_empty_intact_and_damaged(tmp_path: Path) -> None:
    log = AuditLog(tmp_path / "missing.jsonl", clock=Clock())
    empty = log.iter_entries()
    assert empty.entries == () and empty.head_seq == -1
    assert not (tmp_path / "missing.jsonl").exists()  # read-only: never creates the file

    log = make_log(tmp_path, 3)
    snap = log.iter_entries()
    assert [e.seq for e in snap.entries] == [0, 1, 2]
    assert snap.head_seq == 2 and snap.head_hash == snap.entries[-1].entry_hash
    before = log.path.read_bytes()
    log.iter_entries()
    assert log.path.read_bytes() == before

    data = lines(log)
    data[1] = data[1].replace(b'"outcome"', b'"outcomX"')
    write(log, data)
    with pytest.raises(AuditCorruptError):
        log.iter_entries()
