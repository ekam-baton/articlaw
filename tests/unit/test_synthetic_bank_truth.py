"""T-007 ground truth and generator rules. Needs only the standard library and core.money, so
it also runs in the base-only CI job (no optional libraries)."""

from __future__ import annotations

import ast
import copy
import hashlib
import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from core import money
from eval.synthetic_bank import (
    LAYOUT_IDS,
    MARKER,
    GeneratorError,
    GroundTruthError,
    dumps_json,
    generate_statement,
    to_ground_truth,
    verify_ground_truth,
)
from eval.synthetic_bank.fixtures import FIXTURE_SPECS
from eval.synthetic_bank.layouts import Text, paginate

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "eval" / "fixtures" / "synthetic_bank"
SEEDS = (0, 1, 7001, 123456789, 2**63 - 1)


@pytest.mark.parametrize("layout", LAYOUT_IDS)
@pytest.mark.parametrize("seed", SEEDS)
def test_same_seed_gives_identical_ground_truth_and_rows(seed: int, layout: str) -> None:
    a = generate_statement(seed, layout=layout, n_transactions=30)
    b = generate_statement(seed, layout=layout, n_transactions=30)
    assert dumps_json(to_ground_truth(a)) == dumps_json(to_ground_truth(b))
    assert a.transactions == b.transactions  # row content, field by field
    assert a == b


def test_different_seeds_give_different_content() -> None:
    one = generate_statement(1, layout="layout_a")
    two = generate_statement(2, layout="layout_a")
    assert dumps_json(to_ground_truth(one)) != dumps_json(to_ground_truth(two))
    assert [t.description for t in one.transactions] != [t.description for t in two.transactions]


def test_two_layouts_are_structurally_different() -> None:
    a = paginate(generate_statement(5, layout="layout_a", n_transactions=20))
    b = paginate(generate_statement(5, layout="layout_b", n_transactions=20))

    def headers(pages: list[Any]) -> set[str]:
        return {i.text for i in pages[0] if isinstance(i, Text) and i.bold}

    assert {"Withdrawal", "Deposit", "Chq/Ref No."} <= headers(a)
    assert {"Credit", "Debit", "Running Balance", "Particulars"} <= headers(b)
    assert not {"Withdrawal", "Chq/Ref No."} & headers(b)
    assert len(a[0]) != len(b[0])


@pytest.mark.parametrize("layout", LAYOUT_IDS)
def test_every_page_of_every_layout_carries_the_marker(layout: str) -> None:
    pages = paginate(generate_statement(9, layout=layout, n_transactions=60))
    assert len(pages) >= 2  # multi-page, so the marker is checked on each page
    for page in pages:
        assert any(isinstance(i, Text) and i.text == MARKER for i in page)


@pytest.mark.parametrize("layout", LAYOUT_IDS)
@pytest.mark.parametrize("seed", range(40))
def test_balances_are_internally_consistent_with_independent_decimal_arithmetic(
    seed: int, layout: str
) -> None:
    s = generate_statement(seed, layout=layout, n_transactions=25)
    debits = sum((t.debit for t in s.transactions if t.debit is not None), Decimal("0.00"))
    credits_ = sum((t.credit for t in s.transactions if t.credit is not None), Decimal("0.00"))
    assert s.opening_balance + credits_ - debits == s.closing_balance
    running = s.opening_balance
    for t in s.transactions:
        assert (t.debit is None) != (t.credit is None)
        running += (t.credit or Decimal("0.00")) - (t.debit or Decimal("0.00"))
        assert t.balance == running >= 0
        for value in (t.debit, t.credit, t.balance):
            assert value is None or (isinstance(value, Decimal) and value.as_tuple().exponent == -2)
    assert running == s.closing_balance
    verify_ground_truth(to_ground_truth(s))  # and the independent checker agrees


def test_money_in_ground_truth_is_serialised_as_strings() -> None:
    truth = to_ground_truth(generate_statement(3, layout="layout_b"))
    for key in ("opening_balance", "closing_balance", "total_debits", "total_credits"):
        assert isinstance(truth[key], str) and money.from_json_str(truth[key]) is not None
    for row in truth["transactions"]:
        for key in ("debit", "credit", "balance"):
            assert row[key] is None or isinstance(row[key], str)
    assert "e+" not in dumps_json(truth).lower()


def test_money_code_uses_no_float() -> None:
    for name in ("model.py", "truth.py"):
        tree = ast.parse((ROOT / "eval" / "synthetic_bank" / name).read_text("utf-8"))
        for node in ast.walk(tree):
            assert not (isinstance(node, ast.Constant) and isinstance(node.value, float)), name
            assert not (isinstance(node, ast.Name) and node.id == "float"), name


@pytest.mark.parametrize("seed", [-1, 2**63, True, False, 1.5, "7001", None])
def test_invalid_seeds_fail_clearly(seed: object) -> None:
    with pytest.raises(GeneratorError, match="seed"):
        generate_statement(seed, layout="layout_a")  # type: ignore[arg-type]


@pytest.mark.parametrize("layout", ["layout_c", "", None, 3])
def test_invalid_layouts_fail_clearly(layout: object) -> None:
    with pytest.raises(GeneratorError, match="layout"):
        generate_statement(1, layout=layout)  # type: ignore[arg-type]


@pytest.mark.parametrize("n", [0, -5, 201, True, 2.0, "10", None])
def test_invalid_transaction_counts_fail_clearly(n: object) -> None:
    with pytest.raises(GeneratorError, match="n_transactions"):
        generate_statement(1, layout="layout_a", n_transactions=n)  # type: ignore[arg-type]


# ---------------------------------------------- deliberately corrupted ground truth is detected


def good_truth() -> dict[str, Any]:
    return to_ground_truth(generate_statement(11, layout="layout_a", n_transactions=12))


def bump(text: str) -> str:
    return money.to_json_str(money.add(money.from_json_str(text), Decimal("0.01")))


def corrupt_digit(t: dict[str, Any]) -> None:
    t["transactions"][4]["balance"] = bump(t["transactions"][4]["balance"])


def corrupt_closing(t: dict[str, Any]) -> None:
    t["closing_balance"] = bump(t["closing_balance"])


def corrupt_opening(t: dict[str, Any]) -> None:
    t["opening_balance"] = bump(t["opening_balance"])


def remove_row(t: dict[str, Any]) -> None:
    del t["transactions"][3]


def duplicate_row(t: dict[str, Any]) -> None:
    t["transactions"].insert(3, copy.deepcopy(t["transactions"][3]))


def swap_debit_credit(t: dict[str, Any]) -> None:
    row = next(r for r in t["transactions"] if r["debit"] is not None)
    row["debit"], row["credit"] = None, row["debit"]


def change_amount(t: dict[str, Any]) -> None:
    row = next(r for r in t["transactions"] if r["debit"] is not None)
    row["debit"] = bump(row["debit"])


def both_sides(t: dict[str, Any]) -> None:
    t["transactions"][0]["debit"] = t["transactions"][0]["credit"] = "1.00"


def neither_side(t: dict[str, Any]) -> None:
    t["transactions"][0]["debit"] = t["transactions"][0]["credit"] = None


def wrong_total(t: dict[str, Any]) -> None:
    t["total_credits"] = bump(t["total_credits"])


def float_money(t: dict[str, Any]) -> None:
    t["transactions"][0]["balance"] = 12.5


def reorder_dates(t: dict[str, Any]) -> None:
    t["transactions"][-1]["date"] = t["period_start"]


def outside_period(t: dict[str, Any]) -> None:
    t["transactions"][0]["date"] = "2030-01-01"


def drop_marker(t: dict[str, Any]) -> None:
    t["marker"] = "A BANK STATEMENT"


def not_synthetic(t: dict[str, Any]) -> None:
    t["synthetic"] = False


def blank_description(t: dict[str, Any]) -> None:
    t["transactions"][2]["description"] = ""


def renumber(t: dict[str, Any]) -> None:
    t["transactions"][5]["n"] = 99


def no_rows(t: dict[str, Any]) -> None:
    t["transactions"] = []


def zero_amount(t: dict[str, Any]) -> None:
    row = next(r for r in t["transactions"] if r["credit"] is not None)
    row["credit"] = "0.00"


CORRUPTIONS = [
    corrupt_digit,
    corrupt_closing,
    corrupt_opening,
    remove_row,
    duplicate_row,
    swap_debit_credit,
    change_amount,
    both_sides,
    neither_side,
    wrong_total,
    float_money,
    reorder_dates,
    outside_period,
    drop_marker,
    not_synthetic,
    blank_description,
    renumber,
    no_rows,
    zero_amount,
]


def test_the_untouched_ground_truth_passes() -> None:
    verify_ground_truth(good_truth())


@pytest.mark.parametrize("corrupt", CORRUPTIONS, ids=lambda f: f.__name__)
def test_corrupted_ground_truth_is_detected(corrupt: Any) -> None:
    truth = good_truth()
    corrupt(truth)
    with pytest.raises(GroundTruthError):
        verify_ground_truth(truth)


# ------------------------------------------------------- committed fixtures stay reproducible


def test_committed_ground_truth_matches_regeneration_from_its_documented_seed() -> None:
    manifest = json.loads((FIXTURES / "MANIFEST.json").read_text("utf-8"))
    assert [e["name"] for e in manifest["fixtures"]] == [s.name for s in FIXTURE_SPECS]
    for spec, entry in zip(FIXTURE_SPECS, manifest["fixtures"], strict=True):
        expected = dumps_json(
            to_ground_truth(
                generate_statement(
                    spec.seed, layout=spec.layout, n_transactions=spec.n_transactions
                )
            )
        )
        committed = (FIXTURES / f"{spec.name}.truth.json").read_text("utf-8")
        assert committed == expected
        assert hashlib.sha256(committed.encode()).hexdigest() == entry["truth_json_sha256"]
        verify_ground_truth(json.loads(committed))


def test_the_standard_set_has_two_layouts_and_a_protected_file() -> None:
    assert {s.layout for s in FIXTURE_SPECS} == set(LAYOUT_IDS)
    for layout in LAYOUT_IDS:
        assert any(s.layout == layout and s.scanned for s in FIXTURE_SPECS)
    assert any(s.protected for s in FIXTURE_SPECS)


def test_committed_fixtures_stay_small() -> None:
    files = [p for p in FIXTURES.iterdir() if p.is_file()]
    assert files
    for path in files:
        limit = 300_000 if path.name.endswith(".scanned.pdf") else 20_000
        assert path.stat().st_size <= limit, path.name
    assert sum(p.stat().st_size for p in files) <= 600_000


def test_no_fixture_text_resembles_real_identifiers() -> None:
    import re

    blob = "".join(p.read_text("utf-8") for p in FIXTURES.iterdir() if p.suffix in {".json", ".md"})
    assert not re.search(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b", blob)  # PAN shape
    assert not re.search(r"\b\d{12}\b", blob)  # Aadhaar / long account-number shape
    assert not re.search(r"\b[A-Z]{4}0[A-Z0-9]{6}\b", blob)  # IFSC shape
    assert "fictional" in blob.lower() and "SYNTHETIC" in blob
