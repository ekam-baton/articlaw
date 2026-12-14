"""T-005 redaction tests. Every identifier here is synthetic and invalid on purpose."""

from __future__ import annotations

import hashlib

import pytest

from core.redaction import (
    DEFAULT_DETECTORS,
    PREVIEW_WARNING,
    IdentifierKind,
    StructuredIdentifierRedactor,
    payload_sha256,
)

R = StructuredIdentifierRedactor()


def kinds(text: str) -> list[str]:
    return [f.kind.value for f in R.redact(text).findings]


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("PAN ABCDE1234F here", "PAN"),
        ("pan abcde1234f here", "PAN"),
        ("(ABCDE1234F)", "PAN"),
        ("ABCDE1234F,", "PAN"),
        ("GSTIN 27ABCDE1234F1Z5 ok", "GSTIN"),
        ("gstin 27abcde1234f1z5", "GSTIN"),
        ("IFSC ABCD0123456", "IFSC"),
        ("ifsc abcd0a1b2c3", "IFSC"),
        ("mail a.b+c@example.test now", "EMAIL"),
        ("MAIL First.Last@Sub.Example.CO.IN", "EMAIL"),
        ("Aadhaar 2345 6789 0123", "AADHAAR"),
        ("Aadhaar 2345-6789-0123", "AADHAAR"),
        ("Aadhaar 234567890123", "AADHAAR"),
        (
            "grouped 1234 5678 9012",
            "AADHAAR",
        ),  # over-redacts: first digit 0/1 is not a real Aadhaar
        ("phone 9876543210", "PHONE"),
        ("phone 98765 43210", "PHONE"),
        ("phone +91 98765 43210", "PHONE"),
        ("phone +91-9876543210", "PHONE"),
        ("phone 09876543210", "PHONE"),
        ("a/c 1234567890123", "ACCOUNT_NUMBER"),
        ("a/c 123456789", "ACCOUNT_NUMBER"),
        ("a/c 123456789012345678", "ACCOUNT_NUMBER"),
    ],
)
def test_each_identifier_shape_is_masked(text: str, kind: str) -> None:
    result = R.redact(text)
    assert [f.kind.value for f in result.findings] == [kind]
    assert f"[REDACTED:{kind}]" in result.text


def test_masked_text_contains_none_of_the_original_identifiers() -> None:
    source = (
        "PAN ABCDE1234F GSTIN 27ABCDE1234F1Z5 IFSC ABCD0123456 mail x@example.test "
        "Aadhaar 2345 6789 0123 phone 9876543210 acct 1234567890123"
    )
    out = R.redact(source).text
    for fragment in (
        "ABCDE1234F",
        "27ABCDE1234F1Z5",
        "ABCD0123456",
        "x@example.test",
        "2345 6789 0123",
        "9876543210",
        "1234567890123",
    ):
        assert fragment not in out
    assert out.startswith("PAN [REDACTED:PAN] GSTIN [REDACTED:GSTIN]")


def test_twelve_digit_number_starting_91_is_masked_whichever_label_wins() -> None:
    result = R.redact("phone 919876543210")
    assert result.text in {"phone [REDACTED:AADHAAR]", "phone [REDACTED:PHONE]"}
    assert "9198765" not in result.text


def test_gstin_is_not_reported_as_a_pan_plus_leftovers() -> None:
    result = R.redact("27ABCDE1234F1Z5")
    assert result.text == "[REDACTED:GSTIN]"
    assert len(result.findings) == 1


@pytest.mark.parametrize(
    "text",
    [
        "ABCDE12345",  # not PAN shaped
        "ABCDE1234",  # too short
        "XABCDE1234F",  # glued to extra letter
        "ABCDE1234FG",  # glued to extra letter
        "1234",
        "12345678",  # 8 digits
        "Rs 1,23,456.78",
        "01/04/2026",
        "Refund of rupees five hundred",
        "",
    ],
)
def test_ordinary_text_and_short_numbers_are_left_alone(text: str) -> None:
    result = R.redact(text)
    assert result.text == text
    assert result.findings == ()


def test_unicode_digits_cannot_hide_an_identifier() -> None:
    devanagari = "".join(chr(0x0966 + int(d)) for d in "9876543210")
    fullwidth = "".join(chr(0xFF10 + int(d)) for d in "2345678901234")
    assert kinds(f"phone {devanagari}") == ["PHONE"]
    assert kinds(f"acct {fullwidth}") == ["ACCOUNT_NUMBER"]
    out = R.redact(f"phone {devanagari}").text
    assert devanagari not in out


def test_offsets_refer_to_the_original_text_even_with_unicode_digits() -> None:
    text = "नाम ९८७६५४३२१० end"
    (finding,) = R.redact(text).findings
    assert text[finding.start : finding.end] == "९८७६५४३२१०"


def test_overlapping_matches_merge_so_no_fragment_survives() -> None:
    # 18 digits: account-like run, which also contains a phone-shaped and Aadhaar-shaped window.
    text = "ref 234567890123456789 end"
    out = R.redact(text)
    assert "2345" not in out.text
    assert "6789" not in out.text
    assert out.text == "ref [REDACTED:ACCOUNT_NUMBER] end"


def test_adjacent_identifiers_stay_separate() -> None:
    assert kinds("ABCDE1234F ABCDE1235G") == ["PAN", "PAN"]


def test_findings_hold_kind_and_offsets_only_and_counts_work() -> None:
    result = R.redact("ABCDE1234F and ABCDE1235G and a@example.test")
    assert result.counts() == {"PAN": 2, "EMAIL": 1}
    assert all(isinstance(f.start, int) and isinstance(f.end, int) for f in result.findings)
    assert "ABCDE" not in repr(result)
    assert "example.test" not in repr(result)


def test_result_does_not_retain_the_original_text() -> None:
    original = "owner Ravi Kumar PAN ABCDE1234F"
    result = R.redact(original)
    for value in (result.text, repr(result), str(result.findings)):
        assert "ABCDE1234F" not in value
    assert not any(
        original == getattr(result, name, None) for name in ("original", "source", "raw", "input")
    )


def test_names_and_free_text_are_not_detected_and_the_preview_says_so() -> None:
    text = "Payment to Ravi Kumar, 12 Gandhi Road, Pune for rent"
    result = R.redact(text)
    assert result.text == text  # nothing was masked
    preview = result.preview()
    assert preview.startswith(PREVIEW_WARNING)
    assert preview.endswith(text)
    lowered = PREVIEW_WARNING.lower()
    assert "heuristic" in lowered
    assert "names" in lowered
    assert "not detected" in lowered
    assert "free text" in lowered


def test_preview_shows_exactly_the_text_that_will_be_hashed() -> None:
    result = R.redact("PAN ABCDE1234F")
    assert result.preview().endswith(result.text)
    assert result.sha256 == hashlib.sha256(result.text.encode("utf-8")).hexdigest()
    assert result.sha256 == payload_sha256(result.text)


def test_the_payload_hash_changes_when_the_redacted_text_changes() -> None:
    assert R.redact("PAN ABCDE1234F").sha256 == R.redact("PAN ZZZZZ9999Z").sha256  # same mask
    assert R.redact("PAN ABCDE1234F").sha256 != R.redact("PAN ABCDE1234F extra").sha256


def test_every_default_detector_kind_is_covered_by_a_test_here() -> None:
    assert {d.kind for d in DEFAULT_DETECTORS} == set(IdentifierKind) - {IdentifierKind.LISTED_TERM}


def test_non_string_input_is_refused() -> None:
    for bad in (None, 5, b"ABCDE1234F", ["x"]):
        with pytest.raises(TypeError):
            R.redact(bad)  # type: ignore[arg-type]
        with pytest.raises(TypeError):
            payload_sha256(bad)  # type: ignore[arg-type]


def test_payload_hash_refuses_lone_surrogates_rather_than_guessing() -> None:
    with pytest.raises(UnicodeEncodeError):
        payload_sha256("bad \ud800 text")


def test_digit_run_longer_than_any_account_number_is_left_alone() -> None:
    result = R.redact("1" * 50_000)
    assert result.findings == ()


def test_redaction_is_idempotent() -> None:
    once = R.redact("PAN ABCDE1234F phone 9876543210").text
    assert R.redact(once).text == once


def test_overlong_email_local_part_is_still_masked() -> None:
    text = "mail " + "a" * 100 + "@example.test end"
    result = R.redact(text)
    assert result.text == "mail [REDACTED:EMAIL] end"


@pytest.mark.parametrize(
    "hostile",
    [
        "1" * 200_000,
        "a" * 200_000,
        "a." * 100_000,
        "A1" * 100_000,
        "9 " * 100_000,
        "a@" * 100_000,
        "a@" + "b" * 200_000,
        "x@" + "a." * 100_000,
        "2345 " * 60_000,
        "9-" * 100_000,
    ],
)
def test_redaction_time_stays_linear_on_hostile_input(hostile: str) -> None:
    import time

    start = time.perf_counter()
    R.redact(hostile)
    assert time.perf_counter() - start < 5.0  # measured ~0.02-0.06 s; quadratic took 38 s


# ------------------------------------------------------------------ warning text and seal


def test_the_preview_warning_states_every_known_way_redaction_can_fail() -> None:
    lowered = PREVIEW_WARNING.lower()
    for phrase in (
        "heuristic",
        "not guaranteed",
        "split identifiers",
        "unusually spaced identifiers",
        "obfuscated identifiers",
        "may evade detection",
        "residual sensitive information may remain",
        "names that were not listed, addresses, company names and free text are not detected",
        "read every line",
    ):
        assert phrase in lowered, phrase
    assert "does not replace a person" in lowered
    for forbidden in ("guarantees", "perfect", "fully redacted", "safe to send"):
        assert forbidden not in lowered


def test_every_preview_starts_with_the_full_warning() -> None:
    for text in ("", "plain text", "PAN ABCDE1234F"):
        assert R.redact(text).preview().startswith(PREVIEW_WARNING)


def test_results_made_by_the_redactor_are_recognised() -> None:
    from core.redaction import is_issued_result

    assert is_issued_result(R.redact("PAN ABCDE1234F"))
    assert is_issued_result(R.redact(""))


def test_a_hand_built_or_copied_result_is_not_recognised() -> None:
    import dataclasses

    from core.redaction import RedactionResult, is_issued_result

    genuine = R.redact("PAN ABCDE1234F")
    assert not is_issued_result(RedactionResult(text=genuine.text, findings=genuine.findings))
    assert not is_issued_result(dataclasses.replace(genuine, text="PAN ABCDE1234F"))
    assert not is_issued_result(dataclasses.replace(genuine, _seal="0" * 64))
    assert not is_issued_result(dataclasses.replace(genuine, _seal=None))
    assert dataclasses.replace(genuine, findings=()).text == genuine.text  # findings are not sealed
    for bad in (None, "text", genuine.text, object(), genuine.sha256):
        assert not is_issued_result(bad)


def test_the_seal_does_not_show_in_the_repr_or_equality() -> None:
    result = R.redact("PAN ABCDE1234F")
    assert result._seal not in repr(result)
    from core.redaction import RedactionResult

    assert result == RedactionResult(text=result.text, findings=result.findings)


# ------------------------------------------------ detection modes and listed names


def test_every_kind_declares_how_it_was_detected() -> None:
    from core.redaction import DetectionMode

    deterministic = {k for k in IdentifierKind if k.mode is DetectionMode.DETERMINISTIC}
    heuristic = {k for k in IdentifierKind if k.mode is DetectionMode.HEURISTIC}
    listed = {k for k in IdentifierKind if k.mode is DetectionMode.LISTED}
    assert deterministic == {
        IdentifierKind.PAN,
        IdentifierKind.GSTIN,
        IdentifierKind.IFSC,
        IdentifierKind.EMAIL,
    }
    assert heuristic == {
        IdentifierKind.AADHAAR,
        IdentifierKind.PHONE,
        IdentifierKind.ACCOUNT_NUMBER,
    }
    assert listed == {IdentifierKind.LISTED_TERM}
    assert deterministic | heuristic | listed == set(IdentifierKind)


def test_counts_by_mode_and_the_preview_summary_separate_reliable_from_heuristic() -> None:
    result = R.redact("PAN ABCDE1234F mail a@example.test phone 9876543210 acct 1234567890123")
    assert result.counts_by_mode() == {"deterministic": 2, "heuristic": 2, "listed": 0}
    preview = result.preview()
    assert "2 by fixed-format rules" in preview
    assert "2 by shape-only heuristics" in preview
    assert "0 by the firm's listed terms" in preview
    assert preview.startswith(PREVIEW_WARNING) and preview.endswith(result.text)


def test_the_warning_cannot_be_swapped_out_on_a_result() -> None:
    import dataclasses

    result = R.redact("PAN ABCDE1234F")
    assert result.warning == PREVIEW_WARNING
    with pytest.raises(TypeError):
        dataclasses.replace(result, warning="")  # type: ignore[call-arg]
    with pytest.raises((AttributeError, TypeError)):  # Python 3.11 raises TypeError here
        result.warning = ""  # type: ignore[misc]
    assert result.warning == PREVIEW_WARNING


def test_listed_names_are_masked_case_insensitively_across_whitespace() -> None:
    redactor = StructuredIdentifierRedactor(listed_terms=("Ravi Kumar", "Acme Traders"))
    text = "Paid to ravi   KUMAR by Acme\nTraders; ravikumar and Ravi Kumarasamy stay"
    result = redactor.redact(text)
    assert result.text == (
        "Paid to [REDACTED:LISTED_TERM] by [REDACTED:LISTED_TERM]; "
        "ravikumar and Ravi Kumarasamy stay"
    )
    assert result.counts_by_mode() == {"deterministic": 0, "heuristic": 0, "listed": 2}


def test_names_that_are_not_listed_remain_visible_and_the_warning_says_so() -> None:
    redactor = StructuredIdentifierRedactor(listed_terms=("Ravi Kumar",))
    result = redactor.redact("Ravi Kumar paid Sita Devi")
    assert "Sita Devi" in result.text and "Ravi Kumar" not in result.text
    assert "names that were not listed" in result.preview().lower()


def test_listed_terms_combine_with_identifier_detectors_without_leaking_fragments() -> None:
    redactor = StructuredIdentifierRedactor(listed_terms=("Ravi Kumar",))
    result = redactor.redact("Ravi Kumar ABCDE1234F ravi.kumar@example.test")
    assert "Ravi" not in result.text and "ABCDE" not in result.text
    assert "example" not in result.text


def test_a_listed_term_is_matched_literally_not_as_a_pattern() -> None:
    redactor = StructuredIdentifierRedactor(listed_terms=("a.b (c)+",))
    assert redactor.redact("a.b (c)+ x aXb (c)").text == "[REDACTED:LISTED_TERM] x aXb (c)"


def test_invalid_listed_terms_are_refused() -> None:
    from core.redaction import KNOWN_TERM_LIMITS

    for bad in (
        ("ab",),
        (" Ravi",),
        ("Ravi ",),
        ("x" * 81,),
        ("Ravi\nKumar",),
        ("",),
        (5,),
        ("  ",),
    ):
        with pytest.raises(ValueError):
            StructuredIdentifierRedactor(listed_terms=bad)  # type: ignore[arg-type]
    too_many = tuple(f"client {n:03d}" for n in range(KNOWN_TERM_LIMITS["max_terms"] + 1))
    with pytest.raises(ValueError):
        StructuredIdentifierRedactor(listed_terms=too_many)


def test_listed_term_matching_stays_fast_on_hostile_input() -> None:
    import time

    terms = tuple(f"client name {n:03d}" for n in range(100))
    redactor = StructuredIdentifierRedactor(listed_terms=terms)
    for hostile in ("client " * 20_000, "a" * 100_000, "client name 00" * 10_000):
        start = time.perf_counter()
        redactor.redact(hostile)
        assert time.perf_counter() - start < 5.0


def test_a_listed_term_inside_a_longer_word_is_not_masked_on_either_side() -> None:
    redactor = StructuredIdentifierRedactor(listed_terms=("Ravi Kumar",))
    assert redactor.redact("SRavi Kumar and Ravi Kumars").text == "SRavi Kumar and Ravi Kumars"
