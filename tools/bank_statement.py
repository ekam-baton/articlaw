"""CLI for T-012 deterministic bank-statement parsing.

Usage:
    python tools/bank_statement.py statement.pdf [--password PASSWORD]

Prints a JSON result. Unknown layouts exit 2 with ``"UNKNOWN_LAYOUT"`` and no
transactions. The CLI never persists a password; it is only passed in memory to the
PDF/OCR extraction layer.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.bank.parser import BankParseError, parse_pdf  # noqa: E402


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bank_statement.py",
        description="Parse a synthetic bank-statement PDF deterministically.",
    )
    parser.add_argument("pdf", type=Path, help="PDF statement (synthetic fixtures only)")
    parser.add_argument(
        "--password",
        default=None,
        help="document password; not stored and not logged",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        result = parse_pdf(args.pdf, password=args.password)
    except BankParseError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    if result.status != "PARSED":
        print(json.dumps({"status": result.status, "pdf": str(args.pdf)}, indent=2))
        return 2
    print(json.dumps(result.to_dict(), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
