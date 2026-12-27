"""Parent side of the structural probe: start, bound, time out and validate (T-008, Q2).

No argument, environment variable or file carries the password or the path: both travel on the
child's standard input.
"""

from __future__ import annotations

import json
import os
import subprocess  # noqa: S404 - fixed interpreter and module, no shell
import sys
import tempfile
import threading
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Final

from core.ingest.errors import (
    ActiveContentRejected,
    IngestError,
    InspectionIncomplete,
    PageLimitExceeded,
    PasswordRequired,
    PdfReaderUnavailable,
    ProbeFailed,
    ProbeTimeout,
    UnsupportedEncryption,
    WrongPassword,
)
from core.ingest.limits import IngestLimits
from core.ingest.secret import PdfPassword

__all__ = ["ProbeResult", "run_probe"]

MAX_OUTPUT_BYTES: Final = 4096
_MODULE: Final = "core.ingest._probe"
_LABELS: Final = frozenset({"none", "rc4-40", "rc4-128", "aes-128", "aes-256"})
_REJECTIONS: Final[dict[str, type[IngestError]]] = {
    "active_content": ActiveContentRejected,
    "incomplete": InspectionIncomplete,
    "page_limit": PageLimitExceeded,
    "password_required": PasswordRequired,
    "reader_unavailable": PdfReaderUnavailable,
    "unsupported_encryption": UnsupportedEncryption,
    "wrong_password": WrongPassword,
}


@dataclass(frozen=True, slots=True)
class ProbeResult:
    page_count: int
    encryption: str


def _environment() -> dict[str, str]:
    if os.name != "nt":
        return {}
    return {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR") if k in os.environ}


def _command() -> list[str]:
    return [sys.executable, "-I", "-m", _MODULE]


def _kill(process: subprocess.Popen[bytes]) -> None:
    if os.name != "nt":
        with suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, 9)  # its own session, see start_new_session
    process.kill()
    process.wait()


def run_probe(path: Path, limits: IngestLimits, password: PdfPassword | None) -> ProbeResult:
    """Inspect the staged file. Returns facts or raises a typed rejection; never "maybe"."""
    header = {
        "path": str(path),
        "has_password": password is not None,
        "max_pages": limits.max_pages,
        "max_objects": limits.max_objects,
        "max_depth": limits.max_depth,
        "timeout": limits.probe_timeout_s,
        "memory": limits.probe_memory_bytes,
    }
    with tempfile.TemporaryDirectory() as empty:
        try:
            process = subprocess.Popen(  # noqa: S603 - fixed argument list
                _command(),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                cwd=empty,
                env=_environment(),
                close_fds=True,
                start_new_session=os.name != "nt",
            )
        except OSError:
            raise ProbeFailed() from None
        try:
            output = _exchange(process, header, password, limits.probe_timeout_s)
        finally:
            if process.poll() is None:
                _kill(process)
            for stream in (process.stdin, process.stdout):
                if stream is not None:
                    with suppress(OSError):
                        stream.close()
    return _parse(process.returncode, output, limits)


def _exchange(
    process: subprocess.Popen[bytes],
    header: dict[str, object],
    password: PdfPassword | None,
    timeout: float,
) -> bytes:
    stdin, stdout = process.stdin, process.stdout
    assert stdin is not None and stdout is not None  # noqa: S101 - both are pipes
    received: list[bytes] = []

    def read(stream: IO[bytes]) -> None:
        with suppress(OSError, ValueError):
            received.append(stream.read(MAX_OUTPUT_BYTES + 1))

    # A helper thread bounds both the size read and the time waited, on every platform.
    reader = threading.Thread(target=read, args=(stdout,), daemon=True)
    reader.start()
    try:
        stdin.write(json.dumps(header).encode("utf-8") + b"\n")
        if password is not None:
            stdin.write(password.reveal())
        stdin.close()
    except OSError:
        raise ProbeFailed() from None
    reader.join(timeout)
    if reader.is_alive():
        _kill(process)
        reader.join()
        raise ProbeTimeout()
    output = received[0] if received else b""
    if len(output) > MAX_OUTPUT_BYTES:
        raise ProbeFailed()
    try:
        process.wait(timeout)
    except subprocess.TimeoutExpired:
        raise ProbeTimeout() from None
    return output


def _parse(returncode: int, output: bytes, limits: IngestLimits) -> ProbeResult:
    if returncode != 0:
        raise ProbeFailed()
    try:
        answer = json.loads(output)
        if set(answer) == {"status", "code"} and answer["status"] == "rejected":
            raise _REJECTIONS[answer["code"]]()
        if set(answer) != {"status", "pages", "encryption"} or answer["status"] != "ok":
            raise ProbeFailed()
        pages, encryption = answer["pages"], answer["encryption"]
        if type(pages) is not int or not 1 <= pages <= limits.max_pages:
            raise ProbeFailed()
        if encryption not in _LABELS:
            raise ProbeFailed()
    except (ValueError, TypeError, KeyError):
        raise ProbeFailed() from None
    return ProbeResult(pages, encryption)
