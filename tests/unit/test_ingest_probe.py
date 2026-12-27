"""T-008: the structural probe against hostile PDFs (design record Q2, Q2a, Q9)."""

from __future__ import annotations

import ast
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pypdf
import pytest
from pypdf.generic import EncodedStreamObject

from core.ingest import _probe, errors, probe
from core.ingest.errors import (
    ActiveContentRejected,
    InspectionIncomplete,
    PageLimitExceeded,
    PdfReaderUnavailable,
    ProbeFailed,
    ProbeTimeout,
    UnsupportedEncryption,
)
from core.ingest.limits import IngestLimits
from core.ingest.secret import PdfPassword
from tests.support import hostile_pdf as hp
from tests.support import ingest_fixtures as fx

linux_only = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="the memory limit is applied on Linux only"
)


def run(tmp_path: Path, data: bytes, limits: IngestLimits | None = None, phrase: str | None = None):
    path = tmp_path / "input.pdf"
    path.write_bytes(data)
    password = None if phrase is None else PdfPassword(phrase)
    return probe.run_probe(path, limits or IngestLimits(), password)


def with_extra(key: bytes) -> dict[int, bytes]:
    """A one-page document whose catalog points at object 4 through a harmless key."""
    objects = hp.base_objects()
    objects[1] = b"<< /Type /Catalog /Pages 2 0 R /X 4 0 R >>"
    objects[4] = key
    return objects


ACTIVE = {
    "openaction": hp.with_open_action(),
    "embedded": with_extra(b"<< /Type /Filespec /EF << >> >>"),
    "embedded-type": with_extra(b"<< /Type /EmbeddedFile >>"),
    "xfa": with_extra(b"<< /XFA [] >>"),
    "launch": with_extra(b"<< /Type /Annot /A << /S /Launch >> >>"),
    "attachment": with_extra(b"<< /Type /Annot /Subtype /FileAttachment >>"),
    "page-aa": {
        **hp.base_objects(),
        3: b"<< /Type /Page /Parent 2 0 R /AA << >> >>",
    },
    "names": with_extra(b"<< /JavaScript 2 0 R >>"),
    "orphan": {**hp.base_objects(), 9: b"<< /S /JavaScript /JS (x) >>"},
    "nested-array": with_extra(b"<< /A [ [ << /S /SubmitForm >> ] ] >>"),
    "indirect-name": {**with_extra(b"<< /S 5 0 R >>"), 5: b"/GoToR"},
    "escaped-key": with_extra(b"<< /J#53 (x) >>"),
}


@pytest.mark.parametrize("label", sorted(ACTIVE))
@pytest.mark.parametrize("build", [hp.classic, hp.compressed])
def test_active_content_is_rejected(tmp_path: Path, label: str, build) -> None:
    with pytest.raises(ActiveContentRejected):
        run(tmp_path, build(ACTIVE[label]))


def test_raw_scan_alone_would_miss_the_compressed_sample() -> None:
    data = hp.compressed(hp.with_open_action())
    assert b"/OpenAction" not in data and b"/JavaScript" not in data


@pytest.mark.parametrize(
    "data",
    [
        hp.classic(hp.base_objects()),
        hp.compressed(hp.base_objects()),
        hp.classic(with_extra(b"<< /S /URI /URI (https://example.invalid) >>")),
        hp.classic(with_extra(b"<< /Type /Group /S /Transparency >>")),
    ],
    ids=["plain", "compressed", "uri-link", "transparency"],
)
def test_clean_files_are_accepted(tmp_path: Path, data: bytes) -> None:
    assert run(tmp_path, data) == probe.ProbeResult(1, "none")


def test_only_the_final_revision_is_inspected(tmp_path: Path) -> None:
    """A pinned residual: an action that a later revision replaced is not seen."""
    first = hp.classic(hp.with_open_action())
    writer = pypdf.PdfWriter(io.BytesIO(first), incremental=True)
    del writer._root_object["/OpenAction"]
    writer._replace_object(4, pypdf.generic.DictionaryObject())
    out = io.BytesIO()
    writer.write(out)
    assert b"/OpenAction" in out.getvalue()
    assert run(tmp_path, out.getvalue()).page_count == 1


INCONCLUSIVE = {
    "broken-startxref": hp.classic(hp.base_objects(), startxref_shift=7),
    "bad-filter": hp.compressed(hp.base_objects(), objstm_filter=b"/ASCIIHexDecode"),
    "bomb": hp.compressed(hp.base_objects(), objstm_data=hp.flate_bomb(200 * 1024 * 1024)),
    "extends-loop": hp.compressed(hp.base_objects(), objstm_extra=b"/Extends 4 0 R"),
    "garbage-object": hp.classic(with_extra(b"<< /A >>>> broken")),
    "count-lies": hp.classic(
        {**hp.base_objects(), 2: b"<< /Type /Pages /Kids [3 0 R] /Count 2 >>"}
    ),
    "page-loop": hp.classic({**hp.base_objects(), 2: b"<< /Type /Pages /Kids [2 0 R] /Count 1 >>"}),
    "no-pages": hp.classic(hp.base_objects(0)),
    "lying-size-huge": hp.classic(hp.base_objects(), size=300_000),
    "no-trailer": b"%PDF-1.7\nnothing here\n%%EOF\n",
}


@pytest.mark.parametrize("label", sorted(INCONCLUSIVE))
def test_anything_inconclusive_is_rejected(tmp_path: Path, label: str) -> None:
    with pytest.raises(InspectionIncomplete):
        run(tmp_path, INCONCLUSIVE[label])


@pytest.mark.parametrize(
    "data",
    [hp.compressed(hp.base_objects(), hex_xref=True), hp.hex_objstm(hp.base_objects())],
    ids=["xref-stream", "object-stream"],
)
def test_non_flate_structural_filter_is_rejected_even_when_valid(
    tmp_path: Path, data: bytes
) -> None:
    assert len(pypdf.PdfReader(io.BytesIO(data), strict=True).pages) == 1  # the library accepts it
    with pytest.raises(InspectionIncomplete):
        run(tmp_path, data)


def test_action_hidden_behind_a_hybrid_reference_table(tmp_path: Path) -> None:
    data = hp.hybrid(hp.with_open_action(), hidden=4)
    with pytest.raises((ActiveContentRejected, InspectionIncomplete)):
        run(tmp_path, data)
    harmless = {**hp.base_objects(), 4: b"<< /S /JavaScript >>"}
    with pytest.raises((ActiveContentRejected, InspectionIncomplete)):
        run(tmp_path, hp.hybrid(harmless, hidden=4))


def test_office_style_hybrid_file_is_accepted_and_scanned(tmp_path: Path) -> None:
    clean = {**hp.base_objects(), 4: b"<< /Marker true >>"}
    assert run(tmp_path, hp.hybrid_compressed(clean, hidden=4)).page_count == 1
    with pytest.raises(ActiveContentRejected):
        run(tmp_path, hp.hybrid_compressed(hp.with_open_action(), hidden=4))


def test_a_deleted_object_in_an_incremental_update_is_not_a_conflict(tmp_path: Path) -> None:
    base = hp.classic({**hp.base_objects(), 4: b"<< /Marker true >>"})
    previous = int(base.rsplit(b"startxref\n", 1)[1].split()[0])
    update = bytearray(base)
    at = len(update)
    update += b"xref\n0 1\n0000000000 65535 f \n4 1\n0000000000 00001 f \n"
    update += b"trailer\n<< /Size 5 /Root 1 0 R /Prev %d >>\nstartxref\n%d\n%%%%EOF\n" % (
        previous,
        at,
    )
    assert run(tmp_path, bytes(update)).page_count == 1


def test_extends_chain_without_a_loop_is_followed(tmp_path: Path) -> None:
    objects = {**hp.base_objects(), 4: hp.stream(b"/Type /ObjStm /N 0 /First 0", b"")}
    data = hp.compressed(objects, objstm_extra=b"/Extends 4 0 R")
    assert run(tmp_path, data).page_count == 1


def test_lying_size_is_only_a_prefilter(tmp_path: Path) -> None:
    """A small declared /Size passes the byte check; the real count still applies."""
    data = hp.classic(hp.base_objects(5), size=3)
    with pytest.raises(InspectionIncomplete):
        run(tmp_path, data, IngestLimits(max_objects=4))


@pytest.mark.parametrize("build", [hp.classic, hp.compressed])
def test_object_count_over_limit_rejected(tmp_path: Path, build) -> None:
    data = build(hp.base_objects(20))
    assert run(tmp_path, data, IngestLimits(max_objects=60)).page_count == 20
    with pytest.raises(InspectionIncomplete):
        run(tmp_path, data, IngestLimits(max_objects=10))


@pytest.mark.parametrize(
    ("levels", "accepted"), [(8, True), (32, True), (33, False), (100, False), (100_000, False)]
)
def test_nesting_depth_matrix(tmp_path: Path, levels: int, accepted: bool) -> None:
    data = hp.classic(with_extra(hp.nested_array(levels)))
    if accepted:
        assert run(tmp_path, data).page_count == 1
    else:
        with pytest.raises(InspectionIncomplete):
            run(tmp_path, data)


def test_page_tree_depth_and_limit(tmp_path: Path) -> None:
    objects = {1: hp.CATALOG}
    for level in range(2, 8):
        objects[level] = b"<< /Type /Pages /Kids [%d 0 R] /Count 1 >>" % (level + 1)
    objects[8] = b"<< /Type /Page /Parent 7 0 R >>"
    assert run(tmp_path, hp.classic(objects)).page_count == 1
    with pytest.raises(InspectionIncomplete):
        run(tmp_path, hp.classic(objects), IngestLimits(max_depth=4))
    with pytest.raises(PageLimitExceeded):
        run(tmp_path, fx.pdf(3), IngestLimits(max_pages=2))


# ------------------------------------------------------------------ decoding and warnings


def test_only_xref_and_object_streams_are_decoded(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """Hooks a library internal on purpose: an upgrade that moves it must fail loudly here."""
    seen: list[str] = []
    original = EncodedStreamObject.get_data

    def spy(self: EncodedStreamObject) -> bytes:
        seen.append(str(self.get("/Type")))
        return original(self)

    monkeypatch.setattr(EncodedStreamObject, "get_data", spy)
    monkeypatch.setattr(sys, "setrecursionlimit", lambda value: None)
    objects = hp.base_objects()
    objects[3] = b"<< /Type /Page /Parent 2 0 R /Contents 4 0 R /Resources 5 0 R >>"
    objects[4] = hp.stream(b"/Filter /FlateDecode", b"x\x9c\x03\x00\x00\x00\x00\x01")
    objects[5] = b"<< /XObject << /I 6 0 R >> >>"
    objects[6] = hp.stream(b"/Type /XObject /Subtype /Image /Filter /FlateDecode", b"not zlib")
    path = tmp_path / "a.pdf"
    path.write_bytes(hp.compressed(objects))
    request = {"path": str(path), "max_pages": 9, "max_objects": 99, "max_depth": 32}
    assert _probe.inspect(request, None)["pages"] == 1
    assert seen and set(seen) <= {"/XRef", "/ObjStm"}


def test_warning_log_is_a_rejection(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import logging

    real = pypdf.PdfReader

    def noisy(*args: object, **kwargs: object) -> pypdf.PdfReader:
        logging.getLogger("pypdf._reader").warning("guessed something")
        return real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(pypdf, "PdfReader", noisy)
    monkeypatch.setattr(sys, "setrecursionlimit", lambda value: None)
    path = tmp_path / "a.pdf"
    path.write_bytes(fx.pdf())
    request = {"path": str(path), "max_pages": 9, "max_objects": 99, "max_depth": 32}
    with pytest.raises(_probe.Rejected) as caught:
        _probe.inspect(request, None)
    assert caught.value.code == "incomplete"


# ------------------------------------------------------------------ encryption edge cases


@pytest.mark.parametrize(
    "encrypt",
    [
        b"/Filter /Custom /V 1 /R 2",
        b"/Filter /Standard /V 3 /R 3",
    ],
)
def test_unsupported_encryption(tmp_path: Path, encrypt: bytes) -> None:
    keys = b"<< %s /Length 128 /P -4 /O <%s> /U <%s> >>" % (encrypt, b"00" * 32, b"00" * 32)
    data = hp.classic({**hp.base_objects(), 4: keys})
    data = data.replace(b"/Root 1 0 R", b"/Root 1 0 R /Encrypt 4 0 R /ID [<00><00>]")
    with pytest.raises(UnsupportedEncryption):
        run(tmp_path, data, phrase="x")


@pytest.mark.parametrize("module", ["cryptography", "pypdf"])
def test_missing_dependency_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, module: str
) -> None:
    script = (
        f"import sys; sys.modules[{module!r}] = None; from core.ingest import _probe; _probe.main()"
    )
    monkeypatch.setattr(probe, "_command", lambda: [sys.executable, "-I", "-c", script])
    expected = UnsupportedEncryption if module == "cryptography" else PdfReaderUnavailable
    with pytest.raises(expected):
        run(tmp_path, fx.encrypted_pdf("AES-256"), phrase=fx.USER_PHRASE)


# ------------------------------------------------------------------ process control


def test_probe_timeout_kills_child(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[subprocess.Popen[bytes]] = []
    real = subprocess.Popen

    def spy(*args: object, **kwargs: object) -> subprocess.Popen[bytes]:
        started.append(real(*args, **kwargs))  # type: ignore[call-overload]
        return started[-1]

    monkeypatch.setattr(probe.subprocess, "Popen", spy)
    monkeypatch.setattr(
        probe, "_command", lambda: [sys.executable, "-I", "-c", "import time; time.sleep(60)"]
    )
    with pytest.raises(ProbeTimeout):
        run(tmp_path, fx.pdf(), IngestLimits(probe_timeout_s=0.5))
    assert started[0].returncode is not None
    with pytest.raises(ProcessLookupError):
        os.kill(started[0].pid, 0)


GOOD = {"status": "ok", "pages": 1, "encryption": "none"}


@pytest.mark.parametrize(
    "code",
    [
        "print('not json')",
        "print('[1]')",
        "print('x' * 100000)",
        "import sys; sys.exit(1)",
        "pass",
        f"print({json.dumps({**GOOD, 'extra': 1})!r})",
        f"print({json.dumps({**GOOD, 'pages': 0})!r})",
        f"print({json.dumps({**GOOD, 'pages': 301})!r})",
        f"print({json.dumps({**GOOD, 'pages': True})!r})",
        f"print({json.dumps({**GOOD, 'encryption': 'rot13'})!r})",
        f"print({json.dumps({'status': 'rejected', 'code': 'made_up'})!r})",
        f"print({json.dumps(GOOD)!r}); raise SystemExit(1)",
    ],
)
def test_probe_output_schema(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: str) -> None:
    script = "import sys; sys.stdin.buffer.read(); " if "exit" not in code else ""
    monkeypatch.setattr(
        probe, "_command", lambda: [sys.executable, "-I", "-c", script + "\n" + code]
    )
    with pytest.raises(ProbeFailed):
        run(tmp_path, fx.pdf())


@linux_only
def test_memory_bomb_rejected_on_linux(tmp_path: Path) -> None:
    """Under the decoder's own cap, so only the address-space limit can stop it."""
    limits = IngestLimits(probe_memory_bytes=110 * 1024 * 1024)
    assert run(tmp_path, hp.compressed(hp.base_objects()), limits).page_count == 1
    body = b"5 0 " + b"[" + b"0 " * (30 * 1024 * 1024) + b"]"
    import zlib

    objects = {**hp.base_objects(), 4: b"null"}
    data = hp.compressed(objects, packed=(4,), objstm_data=zlib.compress(body))
    with pytest.raises((InspectionIncomplete, ProbeFailed)):
        run(tmp_path, data, limits)


def test_no_probe_claims_more_than_process_separation() -> None:
    texts = [e.message for e in vars(errors).values() if hasattr(e, "message")]
    assert all("sandbox" not in t and "isolat" not in t for t in texts)
    assert "not a sandbox" in (_probe.__doc__ or "")
    tree = ast.parse(Path(_probe.__file__).read_text("utf-8"))
    imported = {
        a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names
    }
    assert not imported & {"socket", "subprocess", "http", "urllib", "multiprocessing"}


# ------------------------------------------------------------------ what separation does and not


def _script(monkeypatch: pytest.MonkeyPatch, code: str) -> None:
    monkeypatch.setattr(probe, "_command", lambda: [sys.executable, "-I", "-c", code])


ANSWER = "import json,os,sys; sys.stdin.buffer.read(); print(json.dumps({'status':'ok',"
ANSWER_END = ",'encryption':'none'}))"


def test_probe_runs_in_separate_process(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _script(monkeypatch, ANSWER + f"'pages':1 if os.getpid() != {os.getpid()} else 2" + ANSWER_END)
    assert run(tmp_path, fx.pdf()).page_count == 1


def test_probe_environment_is_minimal(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("ARTICLAW_CANARY", "leak")
    _script(
        monkeypatch,
        ANSWER + "'pages':1 if 'ARTICLAW_CANARY' not in os.environ else 2" + ANSWER_END,
    )
    assert run(tmp_path, fx.pdf()).page_count == 1


def test_probe_stderr_is_discarded(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    _script(
        monkeypatch,
        ANSWER.replace("print(", "sys.stderr.write('canary-stderr'); print(")
        + "'pages':1"
        + ANSWER_END,
    )
    assert run(tmp_path, fx.pdf()).page_count == 1
    assert "canary-stderr" not in "".join(capfd.readouterr())


@linux_only
def test_child_can_read_outside_the_job_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A pinned LIMITATION: there is no filesystem isolation. A sandbox task would change this."""
    outside = tmp_path / "outside.txt"
    outside.write_text("readable")
    read = f"open({str(outside)!r}).read() == 'readable'"
    _script(monkeypatch, ANSWER + f"'pages':1 if {read} else 2" + ANSWER_END)
    assert run(tmp_path, fx.pdf()).page_count == 1


def test_owner_password_only_file_still_requires_a_password(tmp_path: Path) -> None:
    """An empty user password (restrictions only) is not tried silently."""
    data = fx.encrypted_pdf("AES-128", phrase="")
    with pytest.raises(errors.PasswordRequired):
        run(tmp_path, data)
    assert run(tmp_path, data, phrase="").encryption == "aes-128"


def test_synthetic_t007_fixtures_are_accepted(tmp_path: Path) -> None:
    """Files from an unrelated generator (reportlab), so the probe is not only tested on its own."""
    pytest.importorskip("reportlab")
    pytest.importorskip("PIL")
    pytest.importorskip("openpyxl")
    from eval.synthetic_bank import TEST_PASSWORD
    from eval.synthetic_bank.fixtures import generate_fixture_set

    generate_fixture_set(tmp_path / "set")
    found = sorted((tmp_path / "set").rglob("*.pdf"))
    assert len(found) == 5
    for path in found:
        phrase = TEST_PASSWORD if ".protected." in path.name else None
        password = None if phrase is None else PdfPassword(phrase)
        result = probe.run_probe(path, IngestLimits(), password)
        assert result.page_count >= 1, path.name
        assert result.encryption == ("none" if phrase is None else "rc4-128"), path.name
