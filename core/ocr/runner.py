"""Supervised subprocess execution for an OCR engine.

The engine command reads one JSON request from stdin and writes one JSON result to stdout.
The password, when present, is part of that stdin payload: it is never passed in argv, the
environment, a file or a log. Output is capped, decoded strictly as UTF-8, and the process
group is killed and reaped on timeout or cleanup.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import threading
import time
from contextlib import suppress
from typing import Any

from core.ocr.models import EngineAvailability, OcrFailure, OcrOptions, OcrPageRef, OcrPageResult

_MAX_OUTPUT_BYTES = 16 * 1024 * 1024
_KILL_WAIT_SECONDS = 2.0


class SubprocessOcrEngine:
    """An OCR engine driven by a command that speaks the JSON stdin/stdout contract."""

    def __init__(
        self,
        engine_id: str,
        engine_version: str,
        command: tuple[str, ...] | list[str],
        *,
        timeout: float = 30.0,
    ) -> None:
        if not engine_id or not engine_version:
            raise ValueError("engine_id and engine_version are required")
        if timeout <= 0:
            raise ValueError("timeout must be positive")
        if not command:
            raise ValueError("command must not be empty")
        if any(not isinstance(part, str) or not part for part in command):
            raise ValueError("command entries must be non-empty strings")
        self.engine_id = engine_id
        self.engine_version = engine_version
        self._command = tuple(command)
        self._timeout = float(timeout)

    def availability(self) -> EngineAvailability:
        return "INSTALLED"

    def recognise(self, page: OcrPageRef, options: OcrOptions) -> OcrPageResult:
        request = {
            "input_path": str(page.input_path),
            "input_sha256": page.input_sha256,
            "page_number": page.page_number,
            "page_count": page.page_count,
            "page_width": page.page_width,
            "page_height": page.page_height,
            "page_units": page.page_units,
            "page_origin": page.page_origin,
            "dpi": options.dpi,
            "languages": list(options.languages),
            "password": options.password,
        }
        try:
            proc = subprocess.Popen(  # noqa: S603 - caller-supplied engine command
                list(self._command),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=False,
                bufsize=0,
                start_new_session=os.name == "posix",
                creationflags=(
                    getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if os.name == "nt" else 0
                ),
            )
        except OSError:
            raise OcrFailure(
                "ENGINE_MISSING",
                page_number=page.page_number,
                engine_id=self.engine_id,
                install_hint=(
                    "The OCR engine command could not be found. Install the engine and retry."
                ),
            ) from None
        try:
            return_code, stdout, stderr = self._communicate_capped(
                proc,
                json.dumps(request, separators=(",", ":")).encode("utf-8") + b"\n",
                self._timeout,
                _MAX_OUTPUT_BYTES,
                page.page_number,
                self.engine_id,
            )
        except subprocess.TimeoutExpired:
            self._kill(proc)
            raise OcrFailure(
                "TIMEOUT",
                page_number=page.page_number,
                engine_id=self.engine_id,
                install_hint="The OCR engine exceeded its time limit.",
            ) from None
        except OcrFailure:
            self._kill(proc)
            raise
        except Exception:
            self._kill(proc)
            raise OcrFailure(
                "ENGINE_ERROR",
                page_number=page.page_number,
                engine_id=self.engine_id,
                detail="The OCR engine failed to run.",
            ) from None

        if return_code != 0:
            # Do not echo stderr: it may contain document text, passwords or identifiers.
            raise OcrFailure(
                "CRASH",
                page_number=page.page_number,
                engine_id=self.engine_id,
                detail="The OCR engine exited without a valid result.",
            )
        if len(stdout) > _MAX_OUTPUT_BYTES or len(stderr) > _MAX_OUTPUT_BYTES:
            self._kill(proc)
            raise OcrFailure(
                "OUTPUT_LIMIT",
                page_number=page.page_number,
                engine_id=self.engine_id,
                detail="The OCR engine produced output larger than the allowed limit.",
            )
        try:
            text = stdout.decode("utf-8")
        except UnicodeDecodeError:
            raise OcrFailure(
                "MALFORMED",
                page_number=page.page_number,
                engine_id=self.engine_id,
                detail="The OCR engine returned output that is not valid UTF-8.",
            ) from None
        try:
            payload = json.loads(text)
            if not isinstance(payload, dict) or "result" not in payload:
                raise ValueError("missing result")
            result = OcrPageResult.from_dict(payload["result"])
        except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
            raise OcrFailure(
                "MALFORMED",
                page_number=page.page_number,
                engine_id=self.engine_id,
                detail="The OCR engine returned malformed output.",
            ) from exc
        if not result.text.strip() or not result.lines:
            raise OcrFailure(
                "EMPTY",
                page_number=page.page_number,
                engine_id=self.engine_id,
                detail="The OCR engine returned an empty page result.",
            )
        if result.engine_id != self.engine_id or result.engine_version != self.engine_version:
            raise OcrFailure(
                "MALFORMED",
                page_number=page.page_number,
                engine_id=self.engine_id,
                detail="The OCR result engine identity does not match the requested engine.",
            )
        if stderr:
            # Keep stderr out of logs; the result is enough for a typed failure.
            _ = stderr
        return result

    def _communicate_capped(
        self,
        proc: subprocess.Popen[bytes],
        stdin_bytes: bytes,
        timeout: float,
        limit: int,
        page_number: int,
        engine_id: str,
    ) -> tuple[int, bytes, bytes]:
        """Read stdout/stderr until EOF under one deadline and a hard per-stream cap."""
        out_chunks: list[bytes] = []
        err_chunks: list[bytes] = []
        totals = {"out": 0, "err": 0}
        exceeded = threading.Event()
        lock = threading.Lock()

        def _read(stream: Any, chunks: list[bytes], key: str) -> None:
            while not exceeded.is_set():
                try:
                    data = stream.read(64 * 1024)
                except (OSError, ValueError):
                    return
                if not data:
                    return
                with lock:
                    totals[key] += len(data)
                    if totals[key] > limit:
                        exceeded.set()
                        return
                    chunks.append(data)

        stdout_stream = proc.stdout
        stderr_stream = proc.stderr
        stdin_stream = proc.stdin
        if stdout_stream is None or stderr_stream is None or stdin_stream is None:
            self._kill(proc)
            raise OcrFailure(
                "ENGINE_ERROR",
                page_number=page_number,
                engine_id=engine_id,
                detail="The OCR engine process pipes were unavailable.",
            )

        deadline = time.monotonic() + timeout
        out_reader = threading.Thread(
            target=_read, args=(stdout_stream, out_chunks, "out"), daemon=True
        )
        err_reader = threading.Thread(
            target=_read, args=(stderr_stream, err_chunks, "err"), daemon=True
        )
        out_reader.start()
        err_reader.start()

        def _write_stdin() -> None:
            try:
                stdin_stream.write(stdin_bytes)
                stdin_stream.close()
            except (BrokenPipeError, OSError):
                pass

        writer = threading.Thread(target=_write_stdin, daemon=True)
        writer.start()

        while True:
            if exceeded.is_set():
                self._kill(proc)
                out_reader.join(timeout=_KILL_WAIT_SECONDS)
                err_reader.join(timeout=_KILL_WAIT_SECONDS)
                raise OcrFailure(
                    "OUTPUT_LIMIT",
                    page_number=page_number,
                    engine_id=engine_id,
                    detail="The OCR engine produced output larger than the allowed limit.",
                )
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self._kill(proc)
                out_reader.join(timeout=_KILL_WAIT_SECONDS)
                err_reader.join(timeout=_KILL_WAIT_SECONDS)
                raise subprocess.TimeoutExpired("OCR engine", timeout)
            if proc.poll() is not None:
                drain = min(_KILL_WAIT_SECONDS, max(remaining, 0.01))
                out_reader.join(timeout=drain)
                err_reader.join(timeout=drain)
                if out_reader.is_alive() or err_reader.is_alive():
                    self._kill(proc)
                    out_reader.join(timeout=_KILL_WAIT_SECONDS)
                    err_reader.join(timeout=_KILL_WAIT_SECONDS)
                    raise OcrFailure(
                        "ENGINE_ERROR",
                        page_number=page_number,
                        engine_id=engine_id,
                        detail="The OCR engine output pipes did not close.",
                    )
                break
            time.sleep(min(0.02, remaining))

        writer.join(timeout=min(_KILL_WAIT_SECONDS, max(remaining, 0.01)))
        if writer.is_alive():
            self._kill(proc)
            raise OcrFailure(
                "ENGINE_ERROR",
                page_number=page_number,
                engine_id=engine_id,
                detail="The OCR engine did not consume its input.",
            )
        if exceeded.is_set():
            self._kill(proc)
            out_reader.join(timeout=_KILL_WAIT_SECONDS)
            err_reader.join(timeout=_KILL_WAIT_SECONDS)
            raise OcrFailure(
                "OUTPUT_LIMIT",
                page_number=page_number,
                engine_id=engine_id,
                detail="The OCR engine produced output larger than the allowed limit.",
            )
        return proc.returncode, b"".join(out_chunks), b"".join(err_chunks)

    @staticmethod
    def _kill(proc: subprocess.Popen[Any]) -> None:
        if proc.poll() is not None:
            return
        if os.name == "nt":
            subprocess.run(  # noqa: S603,S607
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],  # noqa: S607
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        else:
            killpg = getattr(os, "killpg", None)
            getpgid = getattr(os, "getpgid", None)
            sigkill = getattr(signal, "SIGKILL", None)
            if callable(killpg) and callable(getpgid) and sigkill is not None:
                with suppress(ProcessLookupError, PermissionError):
                    killpg(getpgid(proc.pid), sigkill)
            else:
                proc.kill()
        try:
            proc.wait(timeout=_KILL_WAIT_SECONDS)
        except subprocess.TimeoutExpired:
            with suppress(OSError):
                proc.kill()
            with suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=1.0)
