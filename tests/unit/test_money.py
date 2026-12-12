from __future__ import annotations

import ast
import json
import random
from decimal import Decimal
from pathlib import Path

import pytest

from core import money
from core.money import (
    FloatMoneyError,
    MoneyError,
    MoneyParseError,
    RoundingPolicy,
    add,
    format_indian,
    from_json_str,
    parse_amount,
    parse_optional_amount,
    quantize_amount,
    subtract,
    to_decimal,
    to_json_str,
    total,
)

D = Decimal


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("0", "0"),
        ("0.00", "0.00"),
        ("1234", "1234"),
        ("1234.50", "1234.50"),  # scale preserved
        (".5", "0.5"),
        ("1,234,567.89", "1234567.89"),  # western grouping
        ("12,34,567.89", "1234567.89"),  # indian grouping
        ("1,23,456", "123456"),
        ("12,345", "12345"),
        ("  1,000  ", "1000"),
        (" 1,000 ", "1000"),  # NBSP around
        ("-1,234.50", "-1234.50"),
        ("+1,234.50", "1234.50"),
        ("−1,234", "-1234"),  # unicode minus
        ("(1,234.50)", "-1234.50"),  # parentheses = negative
        ("( 1,234.50 )", "-1234.50"),
        ("₹1,234.50", "1234.50"),
        ("₹ 12,34,567", "1234567"),
        ("Rs. 1,234", "1234"),
        ("Rs.1,234", "1234"),
        ("rs 1,234", "1234"),
        ("INR 1,234.00", "1234.00"),
        ("-₹1,234", "-1234"),
        ("₹-1,234", "-1234"),
        ("(₹1,234)", "-1234"),
    ],
)
def test_parse_valid(text: str, expected: str) -> None:
    assert parse_amount(text) == D(expected)
    assert to_json_str(parse_amount(text)) == expected


def test_negative_zero_is_normalised() -> None:
    for text in ("-0", "(0.00)", "-0.00"):
        value = parse_amount(text)
        assert value.is_zero()
        assert not value.is_signed()


@pytest.mark.parametrize("text", ["", "   ", " "])
def test_blank_is_error_for_parse_amount(text: str) -> None:
    with pytest.raises(MoneyParseError):
        parse_amount(text)


def test_optional_blank_is_none_but_garbage_still_fails() -> None:
    assert parse_optional_amount(None) is None
    assert parse_optional_amount("  ") is None
    assert parse_optional_amount("1,000") == D("1000")
    with pytest.raises(MoneyParseError):
        parse_optional_amount("abc")
    with pytest.raises(MoneyParseError):
        parse_optional_amount("-")  # a dash is not silently treated as blank


@pytest.mark.parametrize(
    "text",
    [
        "abc",
        "-",
        "1.",
        "1,23,4",  # malformed grouping
        "12,34",
        "1,234,56,789",  # mixed grouping
        "1,2345",
        "1e3",
        "NaN",
        "Infinity",
        "1_000",
        "1.000,50",  # european
        "1 000",
        "1,234.50 Dr",  # direction suffix is not money syntax
        "--5",
        "-(5)",
        "(-5)",
        "(5",
        "5)",
        "$5",
        "١٢٣",  # non-ASCII digits
        "1" * 31,  # too many digits
        "0." + "1" * 13,  # too many places
        "1" * 70,  # too long
    ],
)
def test_parse_invalid(text: str) -> None:
    with pytest.raises(MoneyParseError):
        parse_amount(text)


def test_error_messages_do_not_echo_input() -> None:
    secret = "ACCOUNT-9876-5432-SECRET-" + "x" * 80
    for call in (parse_amount, from_json_str, parse_optional_amount):
        with pytest.raises(MoneyError) as info:
            call(secret)
        assert "SECRET" not in str(info.value)
        assert "9876" not in str(info.value)
    with pytest.raises(MoneyError) as info:
        parse_amount("12abc34SECRET")
    assert "SECRET" not in str(info.value)


@pytest.mark.parametrize("bad", [1.5, 0.0, True, False, None, b"1", [1], 1 + 2j])
def test_to_decimal_rejects_non_money_types(bad: object) -> None:
    with pytest.raises(FloatMoneyError):
        to_decimal(bad)


def test_float_rejected_everywhere() -> None:
    f: object = 1.5
    with pytest.raises(TypeError):
        parse_amount(f)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        add(f, D(1))  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        subtract(D(1), f)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        total([D(1), f])  # type: ignore[list-item]
    with pytest.raises(TypeError):
        quantize_amount(f, places=2, policy=RoundingPolicy.HALF_UP)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        to_json_str(f)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        format_indian(f)  # type: ignore[arg-type]


def test_to_decimal_accepts_int_decimal_str() -> None:
    assert to_decimal(5) == D(5)
    assert to_decimal(D("1.10")) == D("1.10")
    assert to_decimal("(2.50)") == D("-2.50")


@pytest.mark.parametrize("bad", [D("NaN"), D("Infinity"), D("-Infinity"), D("1E+40"), D("1E-20")])
def test_decimal_bounds_enforced(bad: Decimal) -> None:
    with pytest.raises(MoneyError):
        to_decimal(bad)
    with pytest.raises(MoneyError):
        add(bad, D(1))


def test_add_subtract_total_exact() -> None:
    assert add(D("0.1"), D("0.2")) == D("0.3")
    assert subtract(D("0.3"), D("0.1")) == D("0.2")
    assert total([]) == D(0)
    assert total([D("0.1")] * 10) == D("1.0")
    assert total([D("1000000000000000000000000.01"), D("0.01")]) == D(
        "1000000000000000000000000.02"
    )


def test_total_overflow_is_explicit_not_silent() -> None:
    big = D("9" * 30)
    with pytest.raises(MoneyError):
        total([big, big])  # result exceeds MAX_DIGITS


def test_sum_is_order_independent() -> None:
    rng = random.Random(20261212)
    for _ in range(200):
        values = [D(rng.randint(-(10**9), 10**9)).scaleb(-rng.randint(0, 4)) for _ in range(30)]
        expected = total(values)
        rng.shuffle(values)
        assert total(values) == expected
        half = len(values) // 2
        assert add(total(values[:half]), total(values[half:])) == expected


@pytest.mark.parametrize(
    ("amount", "policy", "expected"),
    [
        ("0.125", RoundingPolicy.HALF_UP, "0.13"),
        ("0.135", RoundingPolicy.HALF_UP, "0.14"),
        ("-0.125", RoundingPolicy.HALF_UP, "-0.13"),
        ("0.125", RoundingPolicy.HALF_EVEN, "0.12"),
        ("0.135", RoundingPolicy.HALF_EVEN, "0.14"),
        ("0.129", RoundingPolicy.DOWN, "0.12"),
        ("-0.129", RoundingPolicy.DOWN, "-0.12"),
        ("0.121", RoundingPolicy.UP, "0.13"),
        ("-0.121", RoundingPolicy.UP, "-0.13"),
        ("0.129", RoundingPolicy.FLOOR, "0.12"),
        ("-0.121", RoundingPolicy.FLOOR, "-0.13"),
        ("0.121", RoundingPolicy.CEILING, "0.13"),
        ("-0.129", RoundingPolicy.CEILING, "-0.12"),
        ("1.10", RoundingPolicy.HALF_UP, "1.10"),  # already at scale
        ("1.1", RoundingPolicy.HALF_UP, "1.10"),  # scale extended, value unchanged
    ],
)
def test_quantize_each_policy(amount: str, policy: RoundingPolicy, expected: str) -> None:
    result = quantize_amount(D(amount), places=2, policy=policy)
    assert to_json_str(result) == expected


def test_quantize_zero_places_and_validation() -> None:
    assert quantize_amount(D("2.5"), places=0, policy=RoundingPolicy.HALF_UP) == D(3)
    assert quantize_amount(D("2.5"), places=0, policy=RoundingPolicy.HALF_EVEN) == D(2)
    assert not quantize_amount(D("-0.4"), places=0, policy=RoundingPolicy.HALF_UP).is_signed()
    for bad_places in (-1, 13, True, 1.5):
        with pytest.raises(MoneyError):
            quantize_amount(D(1), places=bad_places, policy=RoundingPolicy.HALF_UP)  # type: ignore[arg-type]
    with pytest.raises(MoneyError):
        quantize_amount(D(1), places=2, policy="HALF_UP")  # type: ignore[arg-type]


def test_rounding_policy_is_required_keyword() -> None:
    with pytest.raises(TypeError):
        quantize_amount(D(1), places=2)  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        quantize_amount(D(1), 2, RoundingPolicy.HALF_UP)  # type: ignore[misc]


def test_json_round_trip_exact_for_generated_values() -> None:
    rng = random.Random(7)
    for _ in range(3000):
        digits = rng.randint(1, 28)
        scale = rng.randint(0, 12)
        sign = rng.choice([1, -1])
        unscaled = rng.randrange(10**digits)
        value = D(sign * unscaled).scaleb(-scale)
        if value.adjusted() >= money.MAX_DIGITS:
            continue
        text = to_json_str(value)
        assert "e" not in text.lower()
        back = from_json_str(text)
        assert back == value or value.is_zero()
        assert to_json_str(back) == text or value.is_zero()
        loaded = json.loads(json.dumps({"amount": text}))["amount"]
        assert from_json_str(loaded) == back


def test_json_string_preserves_scale_and_large_values() -> None:
    assert to_json_str(D("1.10")) == "1.10"
    assert to_json_str(D("1E+3")) == "1000"
    assert (
        to_json_str(D("12345678901234567890.123456789012")) == "12345678901234567890.123456789012"
    )


@pytest.mark.parametrize(
    "bad", ["1,000", "+1", "01", "1e3", " 1", "1 ", "NaN", "₹1", "(1)", "", "1."]
)
def test_from_json_str_is_strict(bad: str) -> None:
    with pytest.raises(MoneyParseError):
        from_json_str(bad)


@pytest.mark.parametrize(
    ("amount", "expected"),
    [
        ("0", "0"),
        ("5", "5"),
        ("999", "999"),
        ("1000", "1,000"),
        ("12345", "12,345"),
        ("100000", "1,00,000"),
        ("1234567", "12,34,567"),
        ("12345678", "1,23,45,678"),
        ("123456789012", "1,23,45,67,89,012"),
        ("1234567.89", "12,34,567.89"),
        ("-1234567.50", "-12,34,567.50"),
        ("-999.5", "-999.5"),
        ("0.00", "0.00"),
        ("1E+3", "1,000"),
    ],
)
def test_format_indian(amount: str, expected: str) -> None:
    assert format_indian(D(amount)) == expected


def test_format_indian_round_trips_through_parser() -> None:
    rng = random.Random(11)
    for _ in range(2000):
        value = D(rng.randint(-(10**15), 10**15)).scaleb(-rng.randint(0, 4))
        assert parse_amount(format_indian(value)) == value or value.is_zero()


def test_money_module_has_no_float_calls_or_literals() -> None:
    tree = ast.parse(Path(money.__file__).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            assert node.func.id != "float", f"float() call at line {node.lineno}"
        if isinstance(node, ast.Constant):
            assert not isinstance(node.value, float), f"float literal at line {node.lineno}"
        if isinstance(node, ast.Attribute):
            assert node.attr not in {"from_float", "__float__"}, f"line {node.lineno}"


def test_hypothesis_properties_when_available() -> None:
    hypothesis = pytest.importorskip("hypothesis")
    st = pytest.importorskip("hypothesis.strategies")

    @hypothesis.given(
        st.decimals(
            allow_nan=False, allow_infinity=False, places=4, min_value=-(10**20), max_value=10**20
        )
    )
    def check(value: Decimal) -> None:
        assert from_json_str(to_json_str(value)) == value
        assert parse_amount(format_indian(value)) == value

    check()
