"""Check the T-009 PDF dependency gate. Exit 0 on exact pins, 2 on failure."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.pdf.dependency import check_pdf_dependencies
from core.pdf.errors import PdfDependencyUnavailable


def main() -> int:
    try:
        versions = check_pdf_dependencies()
    except PdfDependencyUnavailable as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 2
    print("PASS: PDF dependencies at pinned versions")
    for name, version in versions.items():
        print(f"  {name}=={version}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
