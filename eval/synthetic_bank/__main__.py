"""``python -m eval.synthetic_bank --out DIR``: regenerate the standard fixture set."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .fixtures import generate_fixture_set
from .model import GeneratorError


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate the SYNTHETIC bank statement fixtures.")
    parser.add_argument("--out", required=True, type=Path, help="output directory")
    args = parser.parse_args(argv)
    try:
        manifest = generate_fixture_set(args.out)
    except (GeneratorError, ImportError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(f"wrote {manifest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
