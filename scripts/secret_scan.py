"""Minimal, stdlib-only secret scan over git-tracked files.

This is a safety net, not a replacement for GitHub push protection (O-10). It prints
file:line and the rule name only, never the matched text. Exit code 1 on any finding.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

RULES: dict[str, re.Pattern[str]] = {
    "private-key-block": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "aws-access-key-id": re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    "github-token": re.compile(
        r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}\b|github_pat_[A-Za-z0-9_]{30,}"
    ),
    "slack-token": re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    "telegram-bot-token": re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{35}\b"),
    "generic-credential-assignment": re.compile(
        r"""(?ix)\b(?:api[_-]?key|secret|token|passwd|password)\b\s*[:=]\s*["'][A-Za-z0-9/+_\-]{16,}["']"""
    ),
}

MAX_BYTES = 1_000_000


def scan_text(text: str) -> list[tuple[int, str]]:
    """Return (line_number, rule_name) for each finding. Never returns the matched text."""
    findings: list[tuple[int, str]] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        for name, pattern in RULES.items():
            if pattern.search(line):
                findings.append((lineno, name))
    return findings


def tracked_files(root: Path) -> list[Path]:
    out = subprocess.run(  # noqa: S603
        ["git", "ls-files", "-z"],  # noqa: S607
        cwd=root,
        check=True,
        capture_output=True,
    ).stdout
    return [root / p for p in out.decode().split("\0") if p]


def scan_paths(paths: list[Path], root: Path) -> list[str]:
    results: list[str] = []
    for path in paths:
        if not path.is_file() or path.stat().st_size > MAX_BYTES:
            continue
        data = path.read_bytes()
        if b"\0" in data:  # binary (e.g. PDF): skip
            continue
        for lineno, rule in scan_text(data.decode("utf-8", errors="replace")):
            results.append(f"{path.relative_to(root).as_posix()}:{lineno}: {rule}")
    return results


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    findings = scan_paths(tracked_files(root), root)
    for finding in findings:
        print(finding)
    if findings:
        print(f"secret scan FAILED: {len(findings)} finding(s)", file=sys.stderr)
        return 1
    print("secret scan passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
