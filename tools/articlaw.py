"""Run Articlaw W1: bank statement PDF to reviewed Excel.

    python tools/articlaw.py statement.pdf

Synthetic statements only for now: this has not had its independent review.
"""

from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

import pypdf

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.workflow import open_workspace, prepare_statement  # noqa: E402
from tools.review_server import ReviewServer, serve  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Bank statement PDF to reviewed Excel.")
    parser.add_argument("pdf", type=Path)
    parser.add_argument("--workspace", type=Path, default=Path.home() / ".articlaw")
    parser.add_argument("--out", type=Path, help="output .xlsx (default: next to the PDF)")
    parser.add_argument("--port", type=int, default=0)
    args = parser.parse_args(argv)
    output = (args.out or args.pdf.with_suffix(".xlsx")).resolve()
    try:
        if output.exists():
            raise ValueError(f"{output} already exists; use --out to choose another name")
        password = None
        if pypdf.PdfReader(str(args.pdf)).is_encrypted:
            password = getpass.getpass("PDF password: ")
        store, config = open_workspace(args.workspace)
        job_id = prepare_statement(store, config, args.pdf, password=password)
    except Exception as exc:  # every failure is reported; nothing partial is exported
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    server = ReviewServer(store, job_id, args.pdf, output, args.port)
    print("Open this address in a browser on this computer:", flush=True)
    print(f"  {server.url}", flush=True)
    try:
        serve(server)
    except KeyboardInterrupt:
        print("\nStopped. Nothing was exported.")
        return 1
    finally:
        server.server_close()
        store.close()
    print(f"Exported: {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
