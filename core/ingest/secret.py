"""An opaque, in-memory PDF password (T-008, Q10). Never persisted, logged or echoed."""

from __future__ import annotations

from typing import Final, NoReturn

__all__ = ["PdfPassword"]

MAX_PASSWORD_BYTES: Final = 1024
_PLACEHOLDER: Final = "PdfPassword(<hidden>)"


class PdfPassword:
    """Wiping is best effort: copies made by the caller or the interpreter cannot be erased."""

    __slots__ = ("_buffer", "_cleared")

    def __init__(self, value: str) -> None:
        if not isinstance(value, str):
            raise TypeError("a password must be a string")
        try:
            encoded = bytearray(value, "utf-8")
        except UnicodeError:
            raise ValueError("a password must be valid text") from None
        if len(encoded) > MAX_PASSWORD_BYTES:
            raise ValueError("password too long")
        self._buffer = encoded
        self._cleared = False

    def __repr__(self) -> str:
        return _PLACEHOLDER

    __str__ = __repr__

    def __reduce__(self) -> NoReturn:
        raise TypeError("a password cannot be copied or serialised")

    def reveal(self) -> bytearray:
        """The live buffer, only for writing to the probe's pipe."""
        if self._cleared:
            raise ValueError("the password was cleared")
        return self._buffer

    def clear(self) -> None:
        for index in range(len(self._buffer)):
            self._buffer[index] = 0
        self._cleared = True
