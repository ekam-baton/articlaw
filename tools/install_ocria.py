"""Explicit OCRia-nano / LiteParse install and audit command (T-011).

This tool is the only supported owner action that installs the optional dependency or
pulls the model. It never runs at application startup, import or first use. The base
install and core-only jobs do not include it.

Usage:
    python tools/install_ocria.py --dry-run
    python tools/install_ocria.py --execute --model-path /path/to/ocria-nano
    python tools/install_ocria.py --execute --yes --model-path /path/to/ocria-nano

The command prints the licence notice, asks for confirmation (unless --yes), installs
liteparse==2.26.0, optionally pulls ocria-nano, hashes the installed package and model,
and appends one hash-chained audit event. No weights or model cache are written to Git.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import shutil
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.audit import AuditLog  # noqa: E402

LITEPARSE_VERSION = "2.26.0"
MODEL_VERSION = "1.5.2"
DEFAULT_AUDIT_LOG = Path("artifacts/audit/ocria-install.jsonl")

_LICENSE_NOTICE = """\
OCRia-nano / LiteParse explicit installation notice
---------------------------------------------------
LiteParse: Apache-2.0.  See the LiteParse LICENSE and notices.
ONNX Runtime: MIT.
OCRia-nano weights: modified Open RAIL-M / AI Pubs Open RAIL-M. The model card records:
  - free for research and personal use;
  - commercial use allowed for organizations under USD 2M annual revenue and under
    USD 2M total funding;
  - a commercial license is required above those thresholds and for use in a competing
    document parsing/OCR/extraction product or service, whatever the size.
Read the shipped LICENSE before use:
  https://huggingface.co/llamaindex/OCRia-nano/blob/main/LICENSE
This command does not bundle, copy or commit weights or a model cache. Keep the model
outside the repository. The owner must read the shipped licence and record the decision
before first use; this script's confirmation is an operational gate, not a legal
acknowledgement.
"""


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _aggregate_tree_hash(path: Path) -> str:
    """Hash a file or a sorted directory tree as one SHA-256 digest."""
    if path.is_file():
        return _sha256_file(path)
    if not path.is_dir():
        raise FileNotFoundError(f"not a file or directory: {path}")
    digest = hashlib.sha256()
    for file in sorted(item for item in path.rglob("*") if item.is_file()):
        relative = file.relative_to(path).as_posix()
        digest.update(relative.encode("utf-8") + b"\0")
        digest.update(_sha256_file(file).encode("ascii") + b"\n")
    return digest.hexdigest()


def _installed_liteparse_version() -> str | None:
    try:
        return importlib.metadata.version("liteparse")
    except importlib.metadata.PackageNotFoundError:
        return None


def _aggregate_liteparse_package() -> str:
    """Hash the installed liteparse distribution's files as one digest."""
    try:
        distribution = importlib.metadata.distribution("liteparse")
    except importlib.metadata.PackageNotFoundError as exc:
        raise RuntimeError("liteparse is not installed") from exc
    root = Path(distribution.locate_file(""))
    files: list[Path] = []
    for entry in distribution.files or []:
        absolute = Path(distribution.locate_file(entry))
        if absolute.is_file():
            files.append(absolute)
    if not files:
        package = root / "liteparse"
        if package.is_dir():
            return _aggregate_tree_hash(package)
        raise RuntimeError("could not locate liteparse package files")
    digest = hashlib.sha256()
    for file in sorted(set(files)):
        digest.update(file.relative_to(root).as_posix().encode("utf-8") + b"\0")
        digest.update(_sha256_file(file).encode("ascii") + b"\n")
    return digest.hexdigest()


def _build_audit_event(
    *,
    liteparse_version: str,
    model_version: str,
    liteparse_hash: str,
    model_hash: str,
) -> dict[str, object]:
    return {
        "actor": "owner",
        "action": "models.install",
        "object_hashes": {
            f"liteparse_{liteparse_version.replace('.', '_')}": liteparse_hash,
            f"ocria_model_{model_version.replace('.', '_')}": model_hash,
        },
        "outcome": "ok",
    }


def _confirm(assume_yes: bool) -> bool:
    if assume_yes:
        return True
    if not sys.stdin.isatty():
        return False
    try:
        answer = input("Type YES to proceed with the OCRia install and model pull: ")
    except EOFError:
        return False
    return answer.strip() == "YES"


def _install_liteparse(version: str) -> None:
    if _installed_liteparse_version() == version:
        return
    subprocess.run(  # noqa: S603 - fixed argv, no shell
        [sys.executable, "-m", "pip", "install", f"liteparse=={version}"],
        check=True,
    )


def _pull_model() -> None:
    lit = shutil.which("lit")
    if lit is None:
        raise RuntimeError(
            "lit CLI not found on PATH; install it or use --no-pull with an existing model"
        )
    subprocess.run(  # noqa: S603 - fixed argv, no shell
        [lit, "models", "pull", "ocria-nano"],
        check=True,
    )


def _print_plan(args: argparse.Namespace) -> None:
    print("OCRia install plan (no changes made):")
    print(f"  liteparse=={args.liteparse_version}")
    print(f"  ocria-nano model version: {args.model_version}")
    print(f"  pull model: {'no' if args.no_pull else 'yes'}")
    print(f"  model path: {args.model_path or 'not provided (required for --execute)'}")
    print(f"  audit log: {args.audit_log}")
    print("  network: only the explicit pip install / lit models pull after confirmation")
    print("  hashes: installed liteparse package + model path, SHA-256 aggregated")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Explicit OCRia-nano / LiteParse install and audit command.",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--execute",
        action="store_true",
        help="perform the install/model pull after confirmation (default: dry run)",
    )
    mode.add_argument(
        "--dry-run",
        action="store_true",
        help="show the plan and exit without changes (default)",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="skip the interactive confirmation (use only after reading the notice)",
    )
    parser.add_argument(
        "--model-path",
        type=Path,
        help="file or directory holding the ocria-nano model (required for --execute)",
    )
    parser.add_argument(
        "--audit-log",
        type=Path,
        default=DEFAULT_AUDIT_LOG,
        help=f"append-only hash-chained audit log (default: {DEFAULT_AUDIT_LOG})",
    )
    parser.add_argument(
        "--liteparse-version",
        default=LITEPARSE_VERSION,
        help=f"exact LiteParse version (default: {LITEPARSE_VERSION})",
    )
    parser.add_argument(
        "--model-version",
        default=MODEL_VERSION,
        help=f"ocria-nano version recorded in the audit (default: {MODEL_VERSION})",
    )
    parser.add_argument(
        "--no-pull",
        action="store_true",
        help="do not run 'lit models pull ocria-nano'",
    )
    args = parser.parse_args(argv)

    print(_LICENSE_NOTICE)
    if not args.execute:
        _print_plan(args)
        return 0

    if not _confirm(args.yes):
        print("Refusing to proceed without confirmation. No install or audit was written.")
        return 2
    if args.model_path is None:
        print("--model-path is required for --execute so the model hash can be audited.")
        return 2

    try:
        _install_liteparse(args.liteparse_version)
        if not args.no_pull:
            _pull_model()
        installed_version = _installed_liteparse_version()
        if installed_version != args.liteparse_version:
            raise RuntimeError(
                f"installed liteparse version is {installed_version!r}, "
                f"expected {args.liteparse_version!r}"
            )
        if not args.model_path.exists():
            raise FileNotFoundError(f"model path does not exist: {args.model_path}")
        liteparse_hash = _aggregate_liteparse_package()
        model_hash = _aggregate_tree_hash(args.model_path)
        event = _build_audit_event(
            liteparse_version=args.liteparse_version,
            model_version=args.model_version,
            liteparse_hash=liteparse_hash,
            model_hash=model_hash,
        )
        args.audit_log.parent.mkdir(parents=True, exist_ok=True)
        entry = AuditLog(args.audit_log).append(event)
        print(f"OCRia install complete; audit entry seq={entry.seq} at {args.audit_log}")
        print(f"  liteparse=={args.liteparse_version} sha256={liteparse_hash}")
        print(f"  ocria-nano=={args.model_version} sha256={model_hash}")
        return 0
    except Exception as exc:
        print(f"OCRia install failed: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
