"""Upload name validation (T-008, Q6). A name is checked, never cleaned, and then dropped."""

from __future__ import annotations

import unicodedata
from typing import Final

from core.ingest.errors import InvalidUploadName

__all__ = ["validate_upload_name"]

_RESERVED: Final = frozenset(
    {"con", "prn", "aux", "nul", "conin$", "conout$"}
    | {f"{device}{digit}" for device in ("com", "lpt") for digit in "123456789¹²³"}
)


def validate_upload_name(name: str) -> None:
    """Raise ``InvalidUploadName`` for anything unsafe. Returns nothing on purpose."""
    if not isinstance(name, str):
        raise InvalidUploadName()
    text = unicodedata.normalize("NFC", name)
    if (
        not text
        or len(text) > 255
        or text != text.strip()
        or text.startswith(".")
        or text.endswith(".")
        or ".." in text
        # separators, drive letters and alternate data streams
        or any(c in "/\\:" for c in text)
        # control, format (for example right-to-left override), surrogate, unassigned
        or any(unicodedata.category(c).startswith("C") for c in text)
        or text.split(".")[0].rstrip(" ").casefold() in _RESERVED
        or not text.casefold().endswith(".pdf")
    ):
        raise InvalidUploadName()
