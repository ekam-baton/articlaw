"""The standard committed fixture set and the generator entry point."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from .model import TEST_PASSWORD, GeneratorError, Statement, generate_statement
from .render import render_digital_pdf, render_scanned_pdf
from .truth import dumps_json, to_ground_truth, verify_ground_truth, write_xlsx

__all__ = ["FIXTURE_SPECS", "FixtureSpec", "generate_fixture_set", "generate_one"]


@dataclass(frozen=True)
class FixtureSpec:
    name: str
    layout: str
    seed: int
    n_transactions: int
    scanned: bool  # also write an image-only variant
    scan_noise: bool
    protected: bool  # write a password-protected digital variant INSTEAD of the plain digital one


# Fixed, documented seeds. Changing one changes the committed fixtures (a test catches drift).
FIXTURE_SPECS: Final = (
    FixtureSpec("layout_a_001", "layout_a", 7001, 24, True, True, False),
    FixtureSpec("layout_b_001", "layout_b", 7002, 20, True, False, False),
    FixtureSpec("layout_a_protected_001", "layout_a", 7003, 24, False, False, True),
)


def generate_one(
    statement: Statement, out_dir: Path, name: str, *, scanned: bool, noise: bool, protected: bool
) -> list[Path]:
    """Write one statement's files; returns them. Ground truth is verified before anything else."""
    truth = to_ground_truth(statement)
    verify_ground_truth(truth)  # never write a fixture whose truth is inconsistent
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []

    def put(suffix: str, data: bytes) -> None:
        path = out_dir / f"{name}{suffix}"
        path.write_bytes(data)
        written.append(path)

    put(".truth.json", dumps_json(truth).encode("utf-8"))
    xlsx = out_dir / f"{name}.truth.xlsx"
    write_xlsx(truth, xlsx)
    written.append(xlsx)
    if protected:
        put(".protected.pdf", render_digital_pdf(statement, password=TEST_PASSWORD))
    else:
        put(".digital.pdf", render_digital_pdf(statement))
    if scanned:
        put(".scanned.pdf", render_scanned_pdf(statement, seed=statement.seed, noise=noise))
    return written


def generate_fixture_set(out_dir: Path, *, specs: tuple[FixtureSpec, ...] = FIXTURE_SPECS) -> Path:
    """Generate every fixture plus ``MANIFEST.json`` (hashes of the deterministic JSON only)."""
    if not isinstance(out_dir, Path):
        raise GeneratorError("out_dir must be a pathlib.Path")
    entries = []
    for spec in specs:
        statement = generate_statement(
            spec.seed, layout=spec.layout, n_transactions=spec.n_transactions
        )
        files = generate_one(
            statement,
            out_dir,
            spec.name,
            scanned=spec.scanned,
            noise=spec.scan_noise,
            protected=spec.protected,
        )
        truth_json = next(f for f in files if f.name.endswith(".truth.json"))
        entries.append(
            {
                "name": spec.name,
                "layout": spec.layout,
                "seed": spec.seed,
                "files": sorted(f.name for f in files),
                "truth_json_sha256": hashlib.sha256(truth_json.read_bytes()).hexdigest(),
                "password_protected": spec.protected,
            }
        )
    manifest = out_dir / "MANIFEST.json"
    body = {"synthetic": True, "test_password_documented_in": "README.md", "fixtures": entries}
    manifest.write_text(json.dumps(body, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return manifest
