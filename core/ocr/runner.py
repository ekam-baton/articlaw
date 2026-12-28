"""Supervised subprocess execution for an OCR engine.

The engine command reads one JSON request from stdin and writes one JSON result to stdout.
The password, when present, is part of that stdin payload: it is never passed in argv, the
environment, a file or a log. The process is killed by group on timeout or cleanup.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
from contextlib import suppress
from typing import Any

from core.ocr.models import EngineAvailability, OcrFailure, OcrOptions, OcrPageRef, OcrPageResult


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
        proc = subprocess.Popen(  # noqa: S603 - caller-supplied engine command
            list(self._command),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            start_new_session=os.name == "posix",
            creationflags=(
                getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                if os.name == "nt"
                else 0
            ),
        )
        try:
            stdout, stderr = proc.communicate(
                input=json.dumps(request, separators=(",", ":")) + "\n",
                timeout=self._timeout,
            )
        except subprocess.TimeoutExpired:
            self._kill(proc)
            raise OcrFailure(
                "TIMEOUT",
                page_number=page.page_number,
                engine_id=self.engine_id,
                install_hint="The OCR engine exceeded its time limit.",
            ) from None
        if proc.returncode != 0:
            # Do not echo stderr: it may contain document text, passwords or identifiers.
            raise OcrFailure(
                "CRASH",
                page_number=page.page_number,
                engine_id=self.engine_id,
                detail="The OCR engine exited without a valid result.",
            )
        try:
            payload = json.loads(stdout)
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
            return
        killpg = getattr(os, "killpg", None)
        getpgid = getattr(os, "getpgid", None)
        sigkill = getattr(signal, "SIGKILL", None)
        if callable(killpg) and callable(getpgid) and sigkill is not None:
            with suppress(ProcessLookupError, PermissionError):
                killpg(getpgid(proc.pid), sigkill)
        else:
            proc.kill()