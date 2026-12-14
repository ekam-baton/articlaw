"""Heuristic redaction of structured identifiers (MS section 5, T-005). R3 tier.

THIS REDACTION IS IMPERFECT. It finds only identifiers with a recognisable *shape*: PAN, Aadhaar,
GSTIN, IFSC, e-mail, Indian mobile numbers and long digit runs (account numbers). It does NOT
detect personal names, addresses, company names, narrations or any other free text, and it can
be evaded by identifiers that are split, spaced oddly or spelt out. A person must always read the
preview before approving a transfer. ``PREVIEW_WARNING`` is the text every preview must carry.

Design:
- Detection runs on a length-preserving ASCII-digit view of the text, so Unicode digits (for
  example Devanagari or full-width) cannot slip past the digit patterns. Offsets stay valid.
- Overlapping findings are merged into one redacted span, so a partial overlap never leaves a
  fragment of an identifier behind. The first-listed (highest priority) kind labels the span.
- Over-redaction is accepted: a long bare amount or reference number may be masked. Missing an
  identifier is the worse error.
- Results hold only the redacted text and offsets/kinds. The original text is never stored, so a
  result's repr cannot leak it.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import unicodedata
from dataclasses import dataclass, field
from enum import Enum
from typing import Final, Protocol

__all__ = [
    "DEFAULT_DETECTORS",
    "PREVIEW_WARNING",
    "Detector",
    "Finding",
    "IdentifierKind",
    "Redactor",
    "RedactionResult",
    "StructuredIdentifierRedactor",
    "is_issued_result",
    "payload_sha256",
]

PREVIEW_WARNING: Final = (
    "Redaction is heuristic and NOT guaranteed to remove every sensitive detail. Only "
    "structured identifiers (PAN, Aadhaar, GSTIN, IFSC, e-mail, mobile numbers, long "
    "account-like numbers) are masked, and only when they appear in a recognisable shape. "
    "Split identifiers, unusually spaced identifiers and obfuscated identifiers may evade "
    "detection. Names, addresses, company names and free text are NOT detected and remain "
    "visible. Automated redaction does not replace a person: read every line of this preview "
    "before approving."
)


class IdentifierKind(Enum):
    GSTIN = "GSTIN"
    PAN = "PAN"
    IFSC = "IFSC"
    EMAIL = "EMAIL"
    AADHAAR = "AADHAAR"
    PHONE = "PHONE"
    ACCOUNT_NUMBER = "ACCOUNT_NUMBER"


@dataclass(frozen=True, slots=True)
class Detector:
    kind: IdentifierKind
    pattern: re.Pattern[str]


@dataclass(frozen=True, slots=True)
class Finding:
    """Location and kind of one redacted span in the ORIGINAL text. Never holds the content."""

    kind: IdentifierKind
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class RedactionResult:
    """Redacted text plus content-free findings. Does not keep the original text."""

    text: str
    findings: tuple[Finding, ...]
    warning: str = PREVIEW_WARNING
    _seal: object = field(default=None, repr=False, compare=False)

    @property
    def sha256(self) -> str:
        """Hash of the exact redacted payload, the value an approval binds to."""
        return payload_sha256(self.text)

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for finding in self.findings:
            out[finding.kind.value] = out.get(finding.kind.value, 0) + 1
        return out

    def preview(self) -> str:
        """Text to show the approver: the warning first, then exactly what would be sent."""
        return f"{self.warning}\n\n{self.text}"


_SEAL_KEY: Final = secrets.token_bytes(32)  # per process; never stored or logged


def _seal_for(text: str) -> str:
    return hmac.new(_SEAL_KEY, text.encode("utf-8", "surrogatepass"), hashlib.sha256).hexdigest()


def is_issued_result(result: object) -> bool:
    """True only for a ``RedactionResult`` produced by a redactor of this module, whose text is
    still exactly the text it produced.

    The seal is a keyed hash of the text, so copying a result with different text (for example
    ``dataclasses.replace``) invalidates it. The policy gate accepts payloads only in this form,
    so a caller cannot hand it the hash of some other text. Python cannot stop deliberate forgery
    by code running in the same process.
    """
    if type(result) is not RedactionResult or type(result.text) is not str:
        return False
    seal = result._seal
    return type(seal) is str and hmac.compare_digest(seal, _seal_for(result.text))


class Redactor(Protocol):
    def redact(self, text: str) -> RedactionResult: ...


def payload_sha256(text: str) -> str:
    """SHA-256 (lowercase hex) of the UTF-8 bytes of ``text``. Lone surrogates are refused."""
    if type(text) is not str:
        raise TypeError("payload must be a str")
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


_I = re.IGNORECASE | re.ASCII
_B = r"(?<![A-Za-z0-9])"
_E = r"(?![A-Za-z0-9])"

# Ordered by priority: the first kind that matches a span labels it.
DEFAULT_DETECTORS: Final[tuple[Detector, ...]] = (
    Detector(
        IdentifierKind.GSTIN,
        re.compile(_B + r"[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]" + _E, _I),
    ),
    Detector(IdentifierKind.PAN, re.compile(_B + r"[A-Z]{5}[0-9]{4}[A-Z]" + _E, _I)),
    Detector(IdentifierKind.IFSC, re.compile(_B + r"[A-Z]{4}0[A-Z0-9]{6}" + _E, _I)),
    Detector(
        IdentifierKind.EMAIL,
        re.compile(
            r"(?<![A-Za-z0-9._%+\-])[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]{1,63}"
            r"(?:\.[A-Za-z0-9\-]{1,63}){0,8}\.[A-Za-z]{2,24}",
            re.ASCII,
        ),
    ),
    Detector(
        IdentifierKind.AADHAAR,
        re.compile(r"(?<![0-9])[0-9]{4}[ \-]?[0-9]{4}[ \-]?[0-9]{4}(?![0-9])"),
    ),
    Detector(
        IdentifierKind.PHONE,
        re.compile(r"(?<![0-9])(?:\+\s?91[ \-]?|91[ \-]?|0)?[6-9][0-9]{4}[ \-]?[0-9]{5}(?![0-9])"),
    ),
    Detector(IdentifierKind.ACCOUNT_NUMBER, re.compile(r"(?<![0-9])[0-9]{9,18}(?![0-9])")),
)


def _ascii_view(text: str) -> str:
    """Same length as ``text``, with every Unicode decimal digit replaced by its ASCII digit."""
    if text.isascii():
        return text
    out: list[str] = []
    for ch in text:
        digit = unicodedata.decimal(ch, None) if not ch.isascii() else None
        out.append(ch if digit is None else str(digit))
    return "".join(out)


class StructuredIdentifierRedactor:
    """Masks PAN, Aadhaar, GSTIN, IFSC, e-mail, phone and account-like numbers. Heuristic."""

    def __init__(self, detectors: tuple[Detector, ...] = DEFAULT_DETECTORS) -> None:
        self._detectors = detectors

    def redact(self, text: str) -> RedactionResult:
        if type(text) is not str:
            raise TypeError("text must be a str")
        view = _ascii_view(text)
        spans: list[tuple[int, int, int]] = []  # (start, end, priority)
        for priority, detector in enumerate(self._detectors):
            spans.extend((m.start(), m.end(), priority) for m in detector.pattern.finditer(view))
        spans.sort(key=lambda s: (s[0], -(s[1] - s[0]), s[2]))

        merged: list[list[int]] = []  # [start, end, priority of the span that opened the group]
        for start, end, priority in spans:
            if merged and start < merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], end)
            else:
                merged.append([start, end, priority])

        findings = tuple(
            Finding(self._detectors[priority].kind, start, end) for start, end, priority in merged
        )
        pieces: list[str] = []
        cursor = 0
        for finding in findings:
            pieces.append(text[cursor : finding.start])
            pieces.append(f"[REDACTED:{finding.kind.value}]")
            cursor = finding.end
        pieces.append(text[cursor:])
        text_out = "".join(pieces)
        return RedactionResult(text=text_out, findings=findings, _seal=_seal_for(text_out))
