"""Canonical JSON payload and hash helpers for T-009 extraction results."""

from __future__ import annotations

import hashlib
import json

from core.pdf.models import ExtractionResult


def _reject_constant(value: str) -> None:
    raise ValueError(f"non-standard JSON constant: {value}")


def canonical_json_bytes(value: object) -> bytes:
    """Serialize deterministically: sorted keys, compact separators, UTF-8, no NaN/Infinity."""
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def dump_extraction(result: ExtractionResult) -> tuple[bytes, str]:
    """Return the canonical payload bytes and their SHA-256 hex digest."""
    data = canonical_json_bytes(result.to_dict())
    return data, sha256_hex(data)


def load_extraction(data: bytes, *, expected_sha256: str | None = None) -> ExtractionResult:
    """Load and validate an extraction payload, optionally checking its SHA-256 first."""
    if expected_sha256 is not None and sha256_hex(data) != expected_sha256:
        raise ValueError("extraction payload hash mismatch")
    try:
        value = json.loads(data, parse_constant=_reject_constant)
    except json.JSONDecodeError as exc:
        raise ValueError("extraction payload is not valid JSON") from exc
    if not isinstance(value, dict):
        raise ValueError("extraction payload must be a JSON object")
    return ExtractionResult.from_dict(value)
