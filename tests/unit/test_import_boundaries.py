"""Enforces MS 4.3 module boundary rules (T-001).

Rules:
1. Code under core/ never imports tools, utilities, bot, app or dashboard.
2. Only code inside core/ocr/adapters and core/llm/providers may import those packages;
   everything else must go through the registry (lazy, string-based loading).
"""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FORBIDDEN_FROM_CORE = {"tools", "utilities", "bot", "app", "dashboard"}
ADAPTER_PACKAGES = ("core.ocr.adapters", "core.llm.providers")
ADAPTER_DIRS = (Path("core/ocr/adapters"), Path("core/llm/providers"))


def imported_modules(source: str) -> list[str]:
    names: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.append(node.module)
            names.extend(f"{node.module}.{alias.name}" for alias in node.names)
    return names


def violations(rel_path: Path, source: str) -> list[str]:
    """Return human-readable violations for one file (rel_path is relative to repo root)."""
    found: list[str] = []
    in_core = rel_path.parts[:1] == ("core",)
    in_adapter_dir = any(rel_path.is_relative_to(d) for d in ADAPTER_DIRS)
    for mod in imported_modules(source):
        top = mod.split(".")[0]
        if in_core and top in FORBIDDEN_FROM_CORE:
            found.append(f"{rel_path}: core must not import {mod}")
        is_adapter = any(mod == p or mod.startswith(p + ".") for p in ADAPTER_PACKAGES)
        if is_adapter and not in_adapter_dir:
            found.append(f"{rel_path}: only registries may load adapters ({mod})")
    return found


def python_files() -> list[Path]:
    skip = {".git", ".venv", "venv", "build", "node_modules"}
    return [p for p in ROOT.rglob("*.py") if not (set(p.relative_to(ROOT).parts) & skip)]


def test_repository_respects_import_boundaries() -> None:
    problems: list[str] = []
    for path in python_files():
        rel = path.relative_to(ROOT)
        if rel.parts[:2] == ("tests", "unit") and rel.name == Path(__file__).name:
            continue  # this file names the forbidden modules in strings only
        problems.extend(violations(rel, path.read_text(encoding="utf-8")))
    assert problems == []


def test_checker_flags_core_importing_tools() -> None:
    assert violations(Path("core/money.py"), "import tools.bank_statement\n")
    assert violations(Path("core/money.py"), "from utilities import amount_formatter\n")
    assert violations(Path("core/x.py"), "from bot.telegram_bot import run\n")


def test_checker_flags_adapter_imported_outside_adapter_dirs() -> None:
    assert violations(Path("core/pdf/route.py"), "from core.ocr.adapters import liteparse_ocria\n")
    assert violations(Path("tools/bank_statement.py"), "import core.llm.providers.bitnet_cpp\n")


def test_checker_allows_legal_imports() -> None:
    assert violations(Path("tools/bank_statement.py"), "from core.ocr.registry import get\n") == []
    assert violations(Path("core/ocr/adapters/a.py"), "from core.ocr.base import OcrEngine\n") == []
    assert violations(Path("core/llm/providers/p.py"), "import core.llm.providers.fake\n") == []
