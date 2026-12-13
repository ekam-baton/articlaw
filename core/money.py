"""Decimal-only money handling (MS section 11, AGENTS.md rule 3).

This is the only sanctioned way to parse, add, round, serialise and format money.

Design rules:
- Amounts are ``decimal.Decimal``. ``float`` (and ``bool``) is rejected with ``FloatMoneyError``.
- Parsing is exact: it never rounds. Rounding happens only in ``quantize_amount``, which
  requires an explicit ``RoundingPolicy`` (there is no implicit default).
- Arithmetic runs in a context that traps inexact results, so a sum can never be silently
  rounded to the context precision.
- Serialisation is a plain-notation string (never a JSON number, never an exponent).
- Error messages never echo input text (inputs may come from client documents).
"""

from __future__ import annotations

import decimal
import re
from collections.abc import Callable, Iterable, Mapping
from decimal import Decimal
from enum import Enum

__all__ = [
    "MAX_DIGITS",
    "MAX_PLACES",
    "FloatMoneyError",
    "MoneyError",
    "MoneyParseError",
    "MoneyTypeError",
    "RoundingPolicy",
    "add",
    "format_indian",
    "from_json_str",
    "parse_amount",
    "parse_optional_amount",
    "quantize_amount",
    "subtract",
    "to_decimal",
    "to_json_str",
    "total",
]

MAX_DIGITS = 30  # significant integer digits allowed (far beyond any rupee amount)
MAX_PLACES = 12  # finest fractional scale accepted
_MAX_INPUT_CHARS = 64


class MoneyError(Exception):
    """Base class for money errors."""


class MoneyParseError(MoneyError, ValueError):
    """Text could not be read as an amount."""


class MoneyTypeError(MoneyError, TypeError):
    """A value of an unsupported type was passed where money is required."""


class FloatMoneyError(MoneyTypeError):
    """A float or bool was passed where money is required."""


class RoundingPolicy(Enum):
    """Named rounding policies. Pass one explicitly wherever rounding happens."""

    HALF_UP = decimal.ROUND_HALF_UP  # 0.125 -> 0.13; away from zero on ties
    HALF_EVEN = decimal.ROUND_HALF_EVEN  # banker's rounding
    DOWN = decimal.ROUND_DOWN  # toward zero (truncate)
    UP = decimal.ROUND_UP  # away from zero
    FLOOR = decimal.ROUND_FLOOR  # toward negative infinity
    CEILING = decimal.ROUND_CEILING  # toward positive infinity


# Exact arithmetic: any result that does not fit in 60 digits raises instead of rounding.
_EXACT = decimal.Context(
    prec=60,
    traps=[
        decimal.InvalidOperation,
        decimal.DivisionByZero,
        decimal.Overflow,
        decimal.Inexact,
    ],
)
# Rounding is intentional here, so Inexact is not trapped; the policy is passed per call.
_ROUNDING = decimal.Context(
    prec=60,
    traps=[decimal.InvalidOperation, decimal.DivisionByZero, decimal.Overflow],
)

# Ungrouped digits, Western grouping (1,234,567) or Indian grouping (12,34,567). The first
# group of a grouped number may not start with 0 ("0,123" and "007,123" are malformed).
_NUMBER = r"(?:\d+|[1-9]\d{0,2}(?:,\d{3})+|[1-9]\d?(?:,\d{2})*,\d{3})(?:\.\d+)?|\.\d+"
_AMOUNT_RE = re.compile(
    r"(?P<open>\()?\s*(?P<s1>[+\-−])?\s*"
    r"(?P<sym>(?:₹|rs\.?|inr)\s*)?"
    r"(?P<s2>[+\-−])?\s*(?P<num>" + _NUMBER + r")\s*(?P<close>\))?",
    re.IGNORECASE | re.ASCII,
)
_CANONICAL_RE = re.compile(r"-?(?:0|[1-9]\d*)(?:\.\d+)?", re.ASCII)


def _check(value: Decimal) -> Decimal:
    """Validate a Decimal is finite and within money bounds; normalise negative zero."""
    if not value.is_finite():
        raise MoneyError("amount must be finite")
    exponent = value.as_tuple().exponent
    assert isinstance(exponent, int)  # finite  # noqa: S101
    if value.adjusted() >= MAX_DIGITS:
        # The accepted range is unchanged. A zero has no magnitude, so name the real problem.
        raise MoneyError(
            "zero amount has an out-of-range exponent" if value.is_zero() else "amount too large"
        )
    if exponent < -MAX_PLACES:
        raise MoneyError("amount has too many decimal places")
    if value.is_zero():
        # Canonical zero: unsigned, and a positive exponent is dropped (0E+29 is just 0). A zero
        # therefore never carries a scale larger than 0 into arithmetic or serialisation, and no
        # code path ever has to rescale a zero coefficient by 10**exponent.
        return Decimal((0, (0,), min(exponent, 0)))
    return value


def to_decimal(value: object) -> Decimal:
    """Convert ``Decimal``, ``int`` or ``str`` to a checked ``Decimal``.

    Floats and bools raise ``FloatMoneyError``. Strings go through ``parse_amount``.
    """
    if isinstance(value, bool):
        raise FloatMoneyError("bool is not a valid money value")
    if isinstance(value, float):
        raise FloatMoneyError("float values are not accepted for money; use str, int or Decimal")
    if isinstance(value, Decimal):
        return _check(value)
    if isinstance(value, int):
        return _check(Decimal(value))
    if isinstance(value, str):
        return parse_amount(value)
    raise MoneyTypeError(f"unsupported type for money: {type(value).__name__}")


def parse_amount(text: str) -> Decimal:
    """Parse a money string exactly (no rounding). Blank input is an error.

    Accepted: plain digits, Western (1,234,567.89) and Indian (12,34,567.89) grouping,
    optional leading ``Rs``/``Rs.``/``INR``/rupee symbol (refused before a bare ``.5``),
    a leading sign (``-``, ``+``, or Unicode minus) before or after the symbol, and
    parentheses for negatives. A grouped number may not start with 0 (``0,123``).
    Rejected: malformed grouping, exponents, NaN/Infinity, Dr/Cr suffixes, European decimal
    commas, a sign combined with parentheses, and anything over 64 characters.
    """
    if isinstance(text, float):
        raise FloatMoneyError("float values are not accepted for money; use str, int or Decimal")
    if not isinstance(text, str):
        raise MoneyTypeError(f"expected str, got {type(text).__name__}")
    stripped = text.strip()
    if not stripped:
        raise MoneyParseError("blank amount")
    if len(stripped) > _MAX_INPUT_CHARS:
        raise MoneyParseError(f"amount text too long ({len(stripped)} characters)")
    match = _AMOUNT_RE.fullmatch(stripped)
    if match is None:
        raise MoneyParseError(f"invalid amount format ({len(stripped)} characters)")
    signs = [s for s in (match["s1"], match["s2"]) if s]
    paren_open, paren_close = match["open"], match["close"]
    if bool(paren_open) != bool(paren_close):
        raise MoneyParseError("unbalanced parentheses in amount")
    if len(signs) > 1 or (signs and paren_open):
        raise MoneyParseError("ambiguous sign in amount")
    if match["sym"] and match["num"].startswith("."):
        # "Rs .5" / "Rs..5" / "INR.5": refuse to guess between 0.5 and a typo for 5.
        raise MoneyParseError("ambiguous currency symbol before a decimal point")
    negative = bool(paren_open) or (bool(signs) and signs[0] in ("-", "−"))
    value = Decimal(match["num"].replace(",", ""))  # exact: construction ignores the context
    try:
        # copy_negate is exact; unary minus would round to the ambient context precision.
        return _check(value.copy_negate() if negative else value)
    except MoneyError as exc:
        raise MoneyParseError(str(exc)) from None


def parse_optional_amount(text: str | None) -> Decimal | None:
    """Like ``parse_amount`` but blank (or ``None``) returns ``None``.

    For statement columns where an empty debit or credit cell is normal. Anything
    non-blank must still parse; invalid text is never turned into ``None``.
    """
    if text is None or (isinstance(text, str) and not text.strip()):
        return None
    return parse_amount(text)


def add(a: Decimal, b: Decimal) -> Decimal:
    """Exact addition. Raises if the result would need rounding."""
    return _arith(_EXACT.add, a, b)


def subtract(a: Decimal, b: Decimal) -> Decimal:
    """Exact subtraction (``a - b``). Raises if the result would need rounding."""
    return _arith(_EXACT.subtract, a, b)


def _arith(op: Callable[[Decimal, Decimal], Decimal], a: Decimal, b: Decimal) -> Decimal:
    x, y = _need_decimal(a), _need_decimal(b)
    try:
        result = op(x, y)
    except decimal.DecimalException:
        raise MoneyError("arithmetic result not exactly representable") from None
    return _check(result)


def total(values: Iterable[Decimal]) -> Decimal:
    """Exact sum of ``Decimal`` values; empty input gives ``Decimal('0')``.

    Accumulates with Python integers, so it is exact and independent of the ambient decimal
    context. Only the FINAL sum is bounds-checked (MAX_DIGITS), never the partial sums, so
    the outcome (value, scale and success or failure) does not depend on the order of the
    values. The result keeps the finest scale of the inputs (never coarser than 0 places). A
    zero contributes its own scale if it has decimal places (``0.00`` gives ``0.00``) but its
    exponent is never used to scale anything.
    A bare string, bytes, mapping or non-iterable is refused rather than iterated.
    """
    if isinstance(values, (str, bytes, bytearray, Mapping)) or not isinstance(values, Iterable):
        raise MoneyTypeError(f"total() needs an iterable of Decimal, got {type(values).__name__}")
    acc = 0  # unscaled integer; value is acc * 10**exp
    exp = 0
    for value in values:
        sign, digits, value_exp = _need_decimal(value).as_tuple()
        assert isinstance(value_exp, int)  # finite: guaranteed by _need_decimal  # noqa: S101
        coefficient = int("".join(map(str, digits)))
        if value_exp < exp:  # value has a finer scale: rescale the accumulator down to it
            acc *= 10 ** (exp - value_exp)
            exp = value_exp
        elif value_exp > exp and coefficient:  # never rescale a zero by 10**exponent
            coefficient *= 10 ** (value_exp - exp)
        acc += -coefficient if sign else coefficient
    result = Decimal((1 if acc < 0 else 0, tuple(map(int, str(abs(acc)))), exp))
    try:
        return _check(result)
    except MoneyError:
        raise MoneyError("total out of range") from None


def _need_decimal(value: object) -> Decimal:
    if isinstance(value, (bool, float)):
        raise FloatMoneyError("float values are not accepted for money; use str, int or Decimal")
    if not isinstance(value, Decimal):
        raise MoneyTypeError(f"expected Decimal, got {type(value).__name__}")
    return _check(value)


def quantize_amount(amount: Decimal, *, places: int, policy: RoundingPolicy) -> Decimal:
    """Round to ``places`` decimal places using an explicit ``policy`` (no default)."""
    value = _need_decimal(amount)
    if isinstance(places, bool) or not isinstance(places, int) or not 0 <= places <= MAX_PLACES:
        raise MoneyError(f"places must be an integer from 0 to {MAX_PLACES}")
    if not isinstance(policy, RoundingPolicy):
        raise MoneyError("policy must be a RoundingPolicy")
    exponent = Decimal(1).scaleb(-places, context=_ROUNDING)
    return _check(value.quantize(exponent, rounding=policy.value, context=_ROUNDING))


def to_json_str(amount: Decimal) -> str:
    """Serialise to a plain-notation string (no exponent), preserving every digit and scale."""
    return format(_need_decimal(amount), "f")


def from_json_str(text: str) -> Decimal:
    """Strict inverse of ``to_json_str``. Only canonical ``-?digits[.digits]`` is accepted."""
    if not isinstance(text, str):
        raise MoneyTypeError(f"expected str, got {type(text).__name__}")
    if len(text) > _MAX_INPUT_CHARS or _CANONICAL_RE.fullmatch(text) is None:
        raise MoneyParseError("not a canonical money string")
    try:
        return _check(Decimal(text))
    except MoneyError as exc:
        raise MoneyParseError(str(exc)) from None


def format_indian(amount: Decimal) -> str:
    """Format with Indian digit grouping (12,34,567.89). Shows the stored digits exactly.

    No rounding and no currency symbol. Amount-to-words belongs to T-027.
    """
    text = format(_need_decimal(amount), "f")
    sign = ""
    if text.startswith("-"):
        sign, text = "-", text[1:]
    whole, dot, frac = text.partition(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups: list[str] = []
        while len(head) > 2:
            groups.append(head[-2:])
            head = head[:-2]
        if head:
            groups.append(head)
        whole = ",".join(reversed(groups)) + "," + tail
    return f"{sign}{whole}{dot}{frac}"
