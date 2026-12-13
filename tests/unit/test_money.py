from __future__ import annotations

import ast
import decimal
import itertools
import json
import random
import tracemalloc
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

import pytest

from core import money
from core.money import (
    FloatMoneyError,
    MoneyError,
    MoneyParseError,
    MoneyTypeError,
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
    probe = "ACCOUNT-9876-5432-SECRET-" + "x" * 80
    for call in (parse_amount, from_json_str, parse_optional_amount):
        with pytest.raises(MoneyError) as info:
            call(probe)
        assert "SECRET" not in str(info.value)
        assert "9876" not in str(info.value)
    with pytest.raises(MoneyError) as info:
        parse_amount("12abc34SECRET")
    assert "SECRET" not in str(info.value)


@pytest.mark.parametrize("bad", [1.5, 0.0, True, False])
def test_to_decimal_rejects_float_and_bool(bad: object) -> None:
    with pytest.raises(FloatMoneyError):
        to_decimal(bad)


@pytest.mark.parametrize("bad", [None, b"1", [1], 1 + 2j, D(1).__class__])
def test_to_decimal_rejects_other_types(bad: object) -> None:
    with pytest.raises(MoneyTypeError) as info:
        to_decimal(bad)
    assert not isinstance(info.value, FloatMoneyError)  # accurate error class
    assert isinstance(info.value, TypeError)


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
        scale = rng.randint(0, money.MAX_PLACES)
        digit_count = rng.randint(1, money.MAX_DIGITS + scale)
        digits = tuple(rng.randrange(10) for _ in range(digit_count))
        value = D((rng.choice([0, 1]), digits, -scale))  # exact construction, up to 42 digits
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
        scale = rng.randint(0, money.MAX_PLACES)
        digits = tuple(rng.randrange(10) for _ in range(rng.randint(1, money.MAX_DIGITS + scale)))
        value = D((rng.choice([0, 1]), digits, -scale))
        if value.adjusted() >= money.MAX_DIGITS:
            continue
        text = format_indian(value)
        assert parse_amount(text) == value or value.is_zero()
        assert format_indian(parse_amount(text)) == text or value.is_zero()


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


# ---- Regression and boundary tests added in the T-002 review/hardening pass ----

MAX_WIDTH = (
    "9" * money.MAX_DIGITS + "." + "9" * money.MAX_PLACES
)  # 42 digits, the widest legal amount


@pytest.mark.parametrize(
    "template", ["{}", "-{}", "({})", "\u2212{}", "\u20b9-{}", "-\u20b9{}", "+{}"]
)
def test_widest_amount_survives_every_sign_form_exactly(template: str) -> None:
    # Regression: unary minus used the 28-digit ambient context and silently rounded negatives.
    text = template.format(MAX_WIDTH)
    negative = "-" in text or "\u2212" in text or "(" in text
    expected = ("-" if negative else "") + MAX_WIDTH
    assert to_json_str(parse_amount(text)) == expected


def test_29_digit_negative_is_not_rounded() -> None:
    text = "-12345678901234567890123456789.123456"
    assert to_json_str(parse_amount(text)) == text


@pytest.mark.parametrize("prec", [1, 5, 28, 100])
def test_results_do_not_depend_on_ambient_decimal_context(prec: int) -> None:
    with decimal.localcontext() as ctx:
        ctx.prec = prec
        ctx.rounding = decimal.ROUND_DOWN
        ctx.traps[decimal.Inexact] = False
        assert to_json_str(parse_amount("-" + MAX_WIDTH)) == "-" + MAX_WIDTH
        assert to_json_str(parse_amount("(123,456,789.12)")) == "-123456789.12"
        assert to_json_str(add(D("123456789.12"), D("0.01"))) == "123456789.13"
        assert to_json_str(subtract(D("0.01"), D("123456789.12"))) == "-123456789.11"
        assert to_json_str(total([D("1.5")] * 3)) == "4.5"
        rounded = quantize_amount(D("123456.785"), places=2, policy=RoundingPolicy.HALF_UP)
        assert to_json_str(rounded) == "123456.79"
        assert format_indian(D("-" + MAX_WIDTH)) == format_indian(parse_amount("-" + MAX_WIDTH))
        assert from_json_str("-" + MAX_WIDTH) == D("-" + MAX_WIDTH)


@pytest.mark.parametrize(
    "text", ["Rs..5", "Rs .5", "INR.5", "inr .5", "\u20b9.5", "(Rs ..5)", "-Rs .5"]
)
def test_currency_symbol_before_bare_decimal_point_is_refused(text: str) -> None:
    with pytest.raises(MoneyParseError):
        parse_amount(text)


@pytest.mark.parametrize(
    ("text", "expected"),
    [(".5", "0.5"), ("Rs.5", "5"), ("Rs.5.50", "5.50"), ("Rs. 0.5", "0.5"), ("Rs.0.50", "0.50")],
)
def test_unambiguous_decimal_forms_still_parse(text: str, expected: str) -> None:
    assert to_json_str(parse_amount(text)) == expected


@pytest.mark.parametrize("text", ["0,123", "00,000", "007,123", "0,00,000", "01,234", "00,00,000"])
def test_grouped_numbers_cannot_start_with_zero(text: str) -> None:
    with pytest.raises(MoneyParseError):
        parse_amount(text)


@pytest.mark.parametrize(
    "text", ["999", "1,000", "999,999", "1,000,000", "10,00,000", "99,99,999", "1,00,00,000"]
)
def test_grouping_boundaries_accepted(text: str) -> None:
    assert parse_amount(text) == D(text.replace(",", ""))


def test_digit_scale_and_length_boundaries() -> None:
    assert to_json_str(parse_amount("9" * 30)) == "9" * 30
    assert to_json_str(parse_amount("0." + "1" * 12)) == "0." + "1" * 12
    with pytest.raises(MoneyParseError):
        parse_amount("1" + "0" * 30)  # 31 integer digits
    with pytest.raises(MoneyParseError):
        parse_amount("0." + "1" * 13)  # 13 places
    assert parse_amount("0" * 63 + "1") == D(1)  # exactly 64 characters
    with pytest.raises(MoneyParseError):
        parse_amount("0" * 64 + "1")  # 65 characters
    with pytest.raises(MoneyParseError):
        parse_amount(" " * 3 + "1" * 70)


def test_quantize_does_not_exceed_bounds_silently() -> None:
    # Rounding 30 nines up carries into a 31st digit: must be an explicit error, not wrong output.
    with pytest.raises(MoneyError):
        quantize_amount(D("9" * 30 + ".5"), places=0, policy=RoundingPolicy.HALF_UP)


def test_subtract_and_add_to_zero_give_unsigned_zero() -> None:
    result = subtract(D("1.10"), D("1.10"))
    assert result.is_zero() and not result.is_signed()
    assert to_json_str(result) == "0.00"


def test_from_json_str_rejects_non_canonical_and_bounds() -> None:
    for bad in ["00", "-00", "1.", ".5", "1.2.3", "9" * 31, "0." + "1" * 13, "1\n", "\n1"]:
        with pytest.raises(MoneyParseError):
            from_json_str(bad)
    assert from_json_str("-0") == D(0) and not from_json_str("-0").is_signed()


# ---- total(): order independence, exactness and input handling (independent review follow-up) ----

BIG = D("9" * money.MAX_DIGITS)
NEG_BIG = BIG.copy_negate()  # exact; unary minus would round at 28 digits


def test_total_outcome_is_independent_of_order_even_when_partial_sums_overflow() -> None:
    # Regression: [BIG, BIG, -BIG] raised (partial sum out of range); [BIG, -BIG, BIG] did not.
    for perm in itertools.permutations([BIG, BIG, NEG_BIG]):
        assert total(perm) == BIG
    for perm in itertools.permutations([BIG, BIG, NEG_BIG, NEG_BIG]):
        assert total(perm) == D(0)


def test_total_final_overflow_raises_in_every_order() -> None:
    for perm in itertools.permutations([BIG, BIG, D(1)]):
        with pytest.raises(MoneyError, match="out of range"):
            total(perm)
    with pytest.raises(MoneyError):
        total([BIG, D(1)])  # 10**30 is one digit too many
    assert total([BIG, D(-1)]) == D("9" * 29 + "8")


def test_total_matches_an_independent_exact_oracle() -> None:
    rng = random.Random(424242)
    for _ in range(1500):
        values: list[Decimal] = []
        for _ in range(rng.randint(0, 25)):
            places = rng.randint(0, money.MAX_PLACES)
            digit_count = rng.randint(1, 12 + places)
            digits = tuple(rng.randrange(10) for _ in range(digit_count))
            exponent = -places if rng.random() < 0.85 else rng.randint(0, 6)  # includes 1E+n forms
            values.append(D((rng.choice([0, 1]), digits, exponent)))
        expected = sum((Fraction(v) for v in values), Fraction(0))
        result = total(values)
        assert Fraction(result) == expected
        shuffled = values[:]
        rng.shuffle(shuffled)
        again = total(shuffled)
        assert again == result
        assert to_json_str(again) == to_json_str(result)  # same scale, not just same value


def test_total_scale_and_zero_forms() -> None:
    assert to_json_str(total([D("1.1"), D("2.25"), D("3")])) == "6.35"
    assert to_json_str(total([D("1E+3")])) == "1000"
    assert to_json_str(total([D("1E+3"), D("0.5")])) == "1000.5"
    assert to_json_str(total([D("1.10")])) == "1.10"
    assert to_json_str(total([D("0.00"), D("-0.00")])) == "0.00"
    assert to_json_str(total([])) == "0"
    zero = total([D("1.25"), D("-1.25")])
    assert zero.is_zero() and not zero.is_signed()


def test_total_large_batch_is_exact() -> None:
    assert to_json_str(total([D("0.01")] * 100_000)) == "1000.00"
    assert to_json_str(total(D(i) for i in range(1, 10_001))) == "50005000"  # generators work


@pytest.mark.parametrize("bad", ["", "12", b"", b"1", None, 5, D(1), {D(1): 1}, 1.5])
def test_total_refuses_non_iterables_strings_and_mappings(bad: object) -> None:
    with pytest.raises(MoneyTypeError):
        total(bad)  # type: ignore[arg-type]


@pytest.mark.parametrize("element", [1, "1", None, 1.5, True, D("NaN"), D("Infinity")])
def test_total_refuses_bad_elements_without_partial_results(element: object) -> None:
    with pytest.raises(MoneyError):
        total([D(1), element, D(2)])  # type: ignore[list-item]


def test_total_accepts_other_iterables_of_decimals() -> None:
    assert total((D(1), D(2))) == D(3)
    assert total({D(1), D(2)}) == D(3)
    assert total(iter([D("0.5")] * 4)) == D(2)


@pytest.mark.parametrize("prec", [1, 5, 28])
def test_total_ignores_ambient_decimal_context(prec: int) -> None:
    with decimal.localcontext() as ctx:
        ctx.prec = prec
        ctx.rounding = decimal.ROUND_DOWN
        assert to_json_str(total([D(MAX_WIDTH_SHORT), D("0.000000000001")])) == MAX_WIDTH_SHORT_PLUS


MAX_WIDTH_SHORT = "123456789012345678901234567.123456789012"
MAX_WIDTH_SHORT_PLUS = "123456789012345678901234567.123456789013"


# ---- zero values with large positive exponents (second review follow-up) ----


@pytest.mark.parametrize("exponent", [0, 1, 3, 12, 28, 29])
def test_zero_with_positive_exponent_is_accepted_as_plain_unsigned_zero(exponent: int) -> None:
    for zero in (D(f"0E+{exponent}"), D(f"-0E+{exponent}")):
        result = to_decimal(zero)
        assert result == 0
        assert not result.is_signed()
        assert result.as_tuple().exponent == 0  # the positive exponent is dropped, not carried
        assert to_json_str(zero) == "0"
        assert format_indian(zero) == "0"
        assert to_json_str(quantize_amount(zero, places=2, policy=RoundingPolicy.HALF_UP)) == "0.00"
        assert to_json_str(add(zero, D("1.5"))) == "1.5"
        assert to_json_str(subtract(D("1.5"), zero)) == "1.5"


LARGEST_DECIMAL_EXPONENT = 999_999_999_999_999_999  # the default decimal context cannot build more


@pytest.mark.parametrize("exponent", [30, 31, 100, 10**6, 10**9, LARGEST_DECIMAL_EXPONENT])
def test_zero_with_out_of_range_exponent_is_still_rejected_quickly(exponent: int) -> None:
    # The accepted range is unchanged (a zero was already rejected from exponent 30). The error
    # must name the real problem and must never build a huge string or integer.
    zero = D(f"0E+{exponent}")
    for call in (
        lambda: to_decimal(zero),
        lambda: to_json_str(zero),
        lambda: format_indian(zero),
        lambda: add(zero, D(1)),
        lambda: total([zero]),
        lambda: total([D(1), zero, D(2)]),
        lambda: quantize_amount(zero, places=2, policy=RoundingPolicy.HALF_UP),
    ):
        with pytest.raises(MoneyError, match="zero amount has an out-of-range exponent"):
            call()


def test_bounds_for_zero_and_nonzero_values_are_unchanged() -> None:
    assert to_decimal(D("1E+29")) == D("1E+29")  # largest legal magnitude form
    assert to_decimal(D("9" * 30)) == D("9" * 30)
    for too_big in (D("1E+30"), D("1E+100"), D("1" + "0" * 30)):
        with pytest.raises(MoneyError, match="amount too large"):
            to_decimal(too_big)
    # a zero's exponent is its adjusted exponent (Decimal strips leading zero digits): 29 ok, 30 not
    assert to_decimal(D((0, (0, 0, 0), 29))) == 0
    with pytest.raises(MoneyError):
        to_decimal(D((0, (0, 0, 0), 30)))
    # places bound applies to zeros too
    assert to_decimal(D("0E-12")).as_tuple().exponent == -12
    for bad in (D("0E-13"), D("0E-20")):
        with pytest.raises(MoneyError, match="too many decimal places"):
            to_decimal(bad)


def test_total_ignores_positive_exponent_of_zeros() -> None:
    assert to_json_str(total([D("0E+29")])) == "0"
    assert to_json_str(total([D("0E+29")] * 1000)) == "0"
    assert to_json_str(total([D("5.5"), D("0E+29")])) == "5.5"  # scale not changed by the zero
    assert to_json_str(total([D("0E+29"), D("5.5")])) == "5.5"
    assert to_json_str(total([D("1E+29"), D("0E+29")])) == "1" + "0" * 29
    assert to_json_str(total([D("-0E+7"), D("0E+3"), D("-0")])) == "0"
    with pytest.raises(MoneyError):
        total([D(1), D("0E+1000000000"), D(2)])  # rejected, no partial result, no hang


def test_total_scale_rule_for_zeros_with_decimal_places_is_explicit() -> None:
    # A zero with decimal places keeps the finest-scale rule ("0.00" totals as "0.00").
    assert to_json_str(total([D("0.00"), D("0.00")])) == "0.00"
    assert to_json_str(total([D(5), D("0.000")])) == "5.000"


def test_total_never_scales_a_zero_even_if_validation_were_bypassed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Defence in depth: total() itself must not compute 10**exponent for a zero coefficient.
    # Bypass the validation gate so a zero with an enormous exponent reaches the accumulator.
    monkeypatch.setattr(money, "_need_decimal", lambda value: value)
    huge_zero = D("0E+10000000")  # 10**10000000 would allocate several MB and take noticeable time
    tracemalloc.start()
    try:
        result = total([huge_zero, D(1), huge_zero])
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert result == D(1) and result.as_tuple().exponent == 0
    assert peak < 200_000, f"zero was rescaled (peak {peak} bytes)"
