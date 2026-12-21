"""T-007 PDF and XLSX fixtures. Needs the optional ``eval`` extra; the base-only CI job skips this
module explicitly (importorskip) instead of failing or hiding the gap."""

from __future__ import annotations

import io
import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("reportlab", reason="optional 'eval' extra not installed")
pytest.importorskip("PIL", reason="optional 'eval' extra not installed")
pytest.importorskip("openpyxl", reason="optional 'eval' extra not installed")
pypdf = pytest.importorskip("pypdf", reason="optional 'eval' extra not installed")

from core import money  # noqa: E402
from eval.synthetic_bank import (  # noqa: E402
    MARKER,
    TEST_PASSWORD,
    dumps_json,
    generate_statement,
    to_ground_truth,
)
from eval.synthetic_bank.fixtures import FIXTURE_SPECS, generate_fixture_set  # noqa: E402
from eval.synthetic_bank.render import render_digital_pdf, render_scanned_pdf  # noqa: E402
from eval.synthetic_bank.truth import write_xlsx  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "eval" / "fixtures" / "synthetic_bank"


def reader(data: bytes) -> Any:
    return pypdf.PdfReader(io.BytesIO(data))


def page_texts(data: bytes) -> list[str]:
    return [p.extract_text() for p in reader(data).pages]


def shown(layout: str, amount: Decimal) -> str:
    return money.format_indian(amount) if layout == "layout_a" else format(amount, ",f")


@pytest.mark.parametrize("layout", ["layout_a", "layout_b"])
def test_digital_pdf_has_a_usable_text_layer_with_every_value(layout: str) -> None:
    s = generate_statement(21, layout=layout, n_transactions=30)
    texts = page_texts(render_digital_pdf(s))
    assert len(texts) >= 2
    assert all(MARKER in t for t in texts)  # the marker is visible on EVERY page
    blob = "\n".join(texts)
    assert s.bank_name in blob and s.account_number in blob
    assert shown(layout, s.opening_balance) in blob
    assert shown(layout, s.closing_balance) in blob
    for t in s.transactions:
        assert t.description in blob and t.reference in blob
        assert shown(layout, t.balance) in blob
        assert shown(layout, t.debit if t.debit is not None else t.credit or Decimal(0)) in blob
        stamp = f"{t.date:%d/%m/%Y}" if layout == "layout_a" else f"{t.date:%d-%b-%Y}"
        assert stamp in blob


def test_digital_layouts_differ_in_their_actual_text() -> None:
    a = "\n".join(page_texts(render_digital_pdf(generate_statement(5, layout="layout_a"))))
    b = "\n".join(page_texts(render_digital_pdf(generate_statement(5, layout="layout_b"))))
    assert "Withdrawal" in a and "Withdrawal" not in b
    assert "Running Balance" in b and "Running Balance" not in a


@pytest.mark.parametrize("layout", ["layout_a", "layout_b"])
def test_scanned_pdf_is_genuinely_image_only(layout: str) -> None:
    s = generate_statement(21, layout=layout, n_transactions=30)
    r = reader(render_scanned_pdf(s, seed=21))
    assert len(r.pages) >= 2
    for page in r.pages:
        assert page.extract_text().strip() == ""  # no text layer at all
        resources = page.get("/Resources", {})
        assert "/Font" not in resources  # not even an empty font table
        assert "/Annots" not in page
        images = list(page.images)
        assert len(images) == 1
        pixels = images[0].image.convert("L")
        dark = sum(1 for v in pixels.tobytes() if v < 100)
        assert dark > 2000  # real ink (the statement), not a blank page
    assert r.metadata is not None and MARKER in str(r.metadata.title)  # marker is in the metadata


def test_scan_degradation_is_seeded_and_really_applied() -> None:
    s = generate_statement(21, layout="layout_a", n_transactions=10)

    def pixels(data: bytes) -> bytes:
        return bytes(reader(data).pages[0].images[0].image.convert("L").tobytes())

    clean = pixels(render_scanned_pdf(s, seed=1, skew=False, noise=False))
    degraded = pixels(render_scanned_pdf(s, seed=1))
    assert degraded == pixels(render_scanned_pdf(s, seed=1))  # same seed, same scan
    assert degraded != pixels(render_scanned_pdf(s, seed=2))
    assert degraded != clean


def test_scan_and_digital_pages_are_drawn_from_the_same_layout() -> None:
    s = generate_statement(21, layout="layout_b", n_transactions=20)
    assert len(reader(render_scanned_pdf(s, seed=1)).pages) == len(
        page_texts(render_digital_pdf(s))
    )


def test_password_protected_pdf_opens_only_with_the_documented_password() -> None:
    s = generate_statement(31, layout="layout_a", n_transactions=12)
    data = render_digital_pdf(s, password=TEST_PASSWORD)
    r = reader(data)
    assert r.is_encrypted
    with pytest.raises(pypdf.errors.FileNotDecryptedError):
        r.pages[0].extract_text()
    assert reader(data).decrypt("not-the-password") == pypdf.PasswordType.NOT_DECRYPTED
    ok = reader(data)
    assert ok.decrypt(TEST_PASSWORD) != pypdf.PasswordType.NOT_DECRYPTED
    text = "\n".join(p.extract_text() for p in ok.pages)
    assert MARKER in text and s.transactions[0].description in text
    assert b"SYNTHETIC" not in data or MARKER not in data.decode("latin-1")  # not in clear text


def test_documented_password_is_documented_and_obviously_synthetic() -> None:
    readme = (FIXTURES / "README.md").read_text("utf-8")
    assert TEST_PASSWORD in readme
    assert "synthetic" in TEST_PASSWORD.lower()


def test_xlsx_ground_truth_equals_the_json_and_holds_no_float() -> None:
    from openpyxl import load_workbook

    truth = to_ground_truth(generate_statement(41, layout="layout_b", n_transactions=15))
    path = Path(__import__("tempfile").mkdtemp()) / "t.xlsx"
    write_xlsx(truth, path)
    wb = load_workbook(path)
    meta = {r[0].value: r[1].value for r in wb["statement"].iter_rows()}
    assert meta["marker"] == MARKER
    assert money.from_json_str(meta["opening_balance"]) == money.from_json_str(
        truth["opening_balance"]
    )
    rows = list(wb["transactions"].iter_rows(values_only=True))
    assert rows[0] == ("n", "date", "description", "reference", "debit", "credit", "balance")
    assert len(rows) - 1 == len(truth["transactions"])
    for cells, expected in zip(rows[1:], truth["transactions"], strict=True):
        assert cells[2] == expected["description"] and cells[3] == expected["reference"]
        for index, key in ((4, "debit"), (5, "credit"), (6, "balance")):
            assert not isinstance(cells[index], float)  # text or empty, never a float
            assert cells[index] == expected[key]
        assert cells[1] == expected["date"]


# ------------------------------------------------------------- the committed fixture files


def fixture_files(suffix: str) -> list[Path]:
    return sorted(FIXTURES.glob(f"*{suffix}"))


def test_committed_fixture_inventory() -> None:
    assert len(fixture_files(".digital.pdf")) == 2
    assert len(fixture_files(".scanned.pdf")) == 2
    assert len(fixture_files(".protected.pdf")) == 1
    assert (
        len(fixture_files(".truth.json")) == len(fixture_files(".truth.xlsx")) == len(FIXTURE_SPECS)
    )


@pytest.mark.parametrize("path", fixture_files(".digital.pdf"), ids=lambda p: p.name)
def test_committed_digital_fixtures(path: Path) -> None:
    truth = json.loads(
        path.with_name(path.name.replace(".digital.pdf", ".truth.json")).read_text("utf-8")
    )
    texts = page_texts(path.read_bytes())
    assert all(MARKER in t for t in texts)
    blob = "\n".join(texts)
    assert all(t["description"] in blob for t in truth["transactions"])


@pytest.mark.parametrize("path", fixture_files(".scanned.pdf"), ids=lambda p: p.name)
def test_committed_scanned_fixtures(path: Path) -> None:
    r = reader(path.read_bytes())
    assert all(p.extract_text().strip() == "" and "/Font" not in p["/Resources"] for p in r.pages)
    assert all(len(list(p.images)) == 1 for p in r.pages)
    assert MARKER in str(r.metadata.title)  # type: ignore[union-attr]


def test_committed_protected_fixture() -> None:
    (path,) = fixture_files(".protected.pdf")
    r = reader(path.read_bytes())
    assert r.is_encrypted
    assert r.decrypt(TEST_PASSWORD) != pypdf.PasswordType.NOT_DECRYPTED
    assert MARKER in r.pages[0].extract_text()


def test_regenerating_the_set_reproduces_the_logical_content(tmp_path: Path) -> None:
    generate_fixture_set(tmp_path)
    for spec in FIXTURE_SPECS:
        name = f"{spec.name}.truth.json"
        assert (tmp_path / name).read_text("utf-8") == (FIXTURES / name).read_text("utf-8")
    assert (tmp_path / "MANIFEST.json").read_text("utf-8") == (
        FIXTURES / "MANIFEST.json"
    ).read_text("utf-8")
    for path in sorted(tmp_path.glob("*.digital.pdf")):  # PDF content, not bytes
        assert page_texts(path.read_bytes()) == page_texts((FIXTURES / path.name).read_bytes())


def test_generated_output_sizes_are_reasonable() -> None:
    s = generate_statement(1, layout="layout_a", n_transactions=200)
    assert len(render_digital_pdf(s)) < 80_000
    one_page = generate_statement(1, layout="layout_b", n_transactions=18)
    assert len(render_scanned_pdf(one_page, seed=1)) < 300_000


def test_cli_writes_the_set_and_rejects_bad_output_argument(tmp_path: Path) -> None:
    from eval.synthetic_bank.__main__ import main

    assert main(["--out", str(tmp_path / "out")]) == 0
    assert (tmp_path / "out" / "MANIFEST.json").is_file()
    with pytest.raises(SystemExit):
        main([])  # --out is required


def test_ground_truth_json_unchanged_by_rendering() -> None:
    s = generate_statement(51, layout="layout_a")
    before = dumps_json(to_ground_truth(s))
    render_digital_pdf(s)
    render_scanned_pdf(s, seed=51)
    assert dumps_json(to_ground_truth(s)) == before
