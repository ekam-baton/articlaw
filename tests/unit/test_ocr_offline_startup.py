"""Offline/startup: importing core.ocr and the optional adapter must not download."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]

CODE = """
import socket
import sys

class BlockedSocket(socket.socket):
    def __init__(self, *args, **kwargs):
        raise OSError("network blocked in offline startup test")

socket.socket = BlockedSocket
socket.create_connection = lambda *args, **kwargs: (_ for _ in ()).throw(
    OSError("network blocked in offline startup test")
)

import core.ocr
assert 'core.ocr.adapters' not in sys.modules
assert 'liteparse' not in sys.modules

from core.ocr.adapters.liteparse_ocria import LiteParseOcrEngine

engine = LiteParseOcrEngine(use_worker=False)
assert engine.availability() == "NOT_INSTALLED"
assert 'liteparse' not in sys.modules
print("OK")
"""


def test_offline_import_and_startup_do_not_download() -> None:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO) + os.pathsep + env.get("PYTHONPATH", "")
    result = subprocess.run(  # noqa: S603 - fixed argv, no shell
        [sys.executable, "-c", CODE],
        cwd=REPO,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "OK" in result.stdout
