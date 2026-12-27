from __future__ import annotations

import pytest

from core.pdf.payload import canonical_json_bytes, dump_extraction, load_extraction, sha256_hex
from tests.support.pdf_fixtures import make_page, make_result


def test_payload_is_canonical_deterministic_and_roundtrips() -> None:
    result = make_result(make_page())
    first_data, first_hash = dump_extraction(result)
    second_data, second_hash = dump_extraction(result)
    assert first_data == second_data
    assert first_hash == second_hash == sha256_hex(first_data)
    assert b'"page_number":1' in first_data
    assert b' " ' not in first_data  # compact separators
    loaded = load_extraction(first_data, expected_sha256=first_hash)
    assert loaded == result


def test_load_rejects_hash_mismatch() -> None:
    data, _ = dump_extraction(make_result(make_page()))
    with pytest.raises(ValueError, match="hash mismatch"):
        load_extraction(data, expected_sha256="0" * 64)


def test_canonical_json_rejects_non_finite_numbers() -> None:
    with pytest.raises(ValueError, match="not JSON compliant"):
        canonical_json_bytes({"value": float("nan")})
