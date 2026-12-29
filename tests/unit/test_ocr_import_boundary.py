"""Import boundary: importing core.ocr must not pull in a real OCR dependency."""

from __future__ import annotations

import sys


def test_import_core_ocr_does_not_import_adapters() -> None:
    import core.ocr  # noqa: F401

    assert "core.ocr.adapters" not in sys.modules
    assert "ocria" not in sys.modules
    assert "liteparse" not in sys.modules
