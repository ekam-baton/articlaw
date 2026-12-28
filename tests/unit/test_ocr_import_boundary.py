"""Import boundary: importing core.ocr must not pull in a real OCR dependency.

Run in a subprocess so a previous test that imports the optional adapter package
cannot leak into this check.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def test_import_core_ocr_does_not_import_adapters() -> None:
    code = (
        "import sys\n"
        "import core.ocr\n"
        "assert 'core.ocr.adapters' not in sys.modules\n"
        "assert 'ocria' not in sys.modules\n"
        "assert 'liteparse' not in sys.modules\n"
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO) + os.pathsep + env.get("PYTHONPATH", "")
    subprocess.run(  # noqa: S603
        [sys.executable, "-c", code],
        cwd=REPO,
        env=env,
        check=True,
    )
