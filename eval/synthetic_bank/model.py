"""Seeded synthetic statement model (T-007). Pure standard library plus ``core.money``.

Every amount is a ``decimal.Decimal`` built and combined through ``core.money``; no float ever
touches a monetary value. The same seed and arguments always give the same statement.
"""

from __future__ import annotations

import calendar
import random
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Final

from core import money

__all__ = [
    "LAYOUT_IDS",
    "MARKER",
    "MAX_SEED",
    "MAX_TRANSACTIONS",
    "TEST_PASSWORD",
    "GeneratorError",
    "Statement",
    "Transaction",
    "generate_statement",
]

MARKER: Final = "SYNTHETIC — NOT A REAL BANK STATEMENT"
# Documented, deliberately fake password for the encrypted fixture. It protects nothing real.
TEST_PASSWORD: Final = "synthetic-test-only"  # noqa: S105
LAYOUT_IDS: Final = ("layout_a", "layout_b")
MAX_SEED: Final = 2**63 - 1
MAX_TRANSACTIONS: Final = 200
_BANKS: Final = {
    "layout_a": "Northwind Example Bank (fictional)",
    "layout_b": "Lumen Demo Co-operative Bank (fictional)",
}
_ZERO: Final = Decimal("0.00")
_KINDS: Final = (
    "UPI-DEMO MERCHANT",
    "NEFT-SYNTH TRADERS",
    "POS SYNTHETIC STORE",
    "ATM WDL SYNTHETIC ATM",
    "IMPS-TEST PAYEE",
    "BILL PAY DEMO UTILITY",
)
_CREDITS: Final = (
    "SALARY SYNTHETIC EMPLOYER LTD",
    "NEFT-SYNTH CUSTOMER",
    "UPI-DEMO REFUND",
    "INTEREST CREDIT SYNTHETIC",
)


class GeneratorError(ValueError):
    """Invalid seed or generator argument. Raised instead of guessing a default."""


@dataclass(frozen=True)
class Transaction:
    n: int
    date: date
    description: str
    reference: str
    debit: Decimal | None
    credit: Decimal | None
    balance: Decimal


@dataclass(frozen=True)
class Statement:
    seed: int
    layout: str
    bank_name: str
    holder_name: str
    account_number: str
    period_start: date
    period_end: date
    opening_balance: Decimal
    closing_balance: Decimal
    transactions: tuple[Transaction, ...]


def _amount(rng: random.Random, low: int, high: int) -> Decimal:
    rupees, paise = rng.randint(low, high), rng.randint(0, 99)
    return money.parse_amount(f"{rupees}.{paise:02d}")


def _check_args(seed: object, layout: object, n_transactions: object) -> tuple[int, str, int]:
    if isinstance(seed, bool) or not isinstance(seed, int) or not 0 <= seed <= MAX_SEED:
        raise GeneratorError(f"seed must be an integer from 0 to {MAX_SEED}")
    if not isinstance(layout, str) or layout not in LAYOUT_IDS:
        raise GeneratorError(f"layout must be one of {', '.join(LAYOUT_IDS)}")
    if (
        isinstance(n_transactions, bool)
        or not isinstance(n_transactions, int)
        or not 1 <= n_transactions <= MAX_TRANSACTIONS
    ):
        raise GeneratorError(f"n_transactions must be an integer from 1 to {MAX_TRANSACTIONS}")
    return seed, layout, n_transactions


def generate_statement(seed: int, *, layout: str, n_transactions: int = 32) -> Statement:
    """Build one fictional statement. Balances never go negative."""
    seed, layout, n_transactions = _check_args(seed, layout, n_transactions)
    rng = random.Random(seed)  # noqa: S311 - reproducible fixtures, not security
    month = rng.randint(1, 12)
    last_day = calendar.monthrange(2026, month)[1]
    days = sorted(rng.randint(1, last_day) for _ in range(n_transactions))
    opening = _amount(rng, 20_000, 90_000)
    balance = opening
    rows: list[Transaction] = []
    for index, day in enumerate(days, start=1):
        as_credit = rng.randint(1, 100) <= 35
        amount = _amount(rng, 500, 60_000) if as_credit else _amount(rng, 10, 25_000)
        if not as_credit and money.subtract(balance, amount) < _ZERO:
            as_credit = True  # never overdraw: make it a credit instead
            amount = _amount(rng, 500, 60_000)
        if as_credit:
            balance = money.add(balance, amount)
            text = rng.choice(_CREDITS)
        else:
            balance = money.subtract(balance, amount)
            text = f"{rng.choice(_KINDS)} {rng.randint(1, 99):02d}"
        rows.append(
            Transaction(
                n=index,
                date=date(2026, month, day),
                description=text,
                reference=f"SYN{rng.randint(0, 999_999):06d}",
                debit=None if as_credit else amount,
                credit=amount if as_credit else None,
                balance=balance,
            )
        )
    return Statement(
        seed=seed,
        layout=layout,
        bank_name=_BANKS[layout],
        holder_name="TEST ACCOUNT HOLDER ONE",
        account_number=f"SYN-ACC-{seed % 10_000:04d}-FAKE",
        period_start=date(2026, month, 1),
        period_end=date(2026, month, last_day),
        opening_balance=opening,
        closing_balance=balance,
        transactions=tuple(rows),
    )
