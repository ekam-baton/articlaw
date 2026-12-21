"""Deterministic SYNTHETIC bank statement fixtures and ground truth (T-007).

Ground-truth side (needs only the standard library and ``core.money``): ``generate_statement``,
``to_ground_truth``, ``verify_ground_truth``. PDF/XLSX side (optional ``eval`` extra: reportlab,
Pillow, openpyxl; pypdf for tests): ``render_*``, ``write_xlsx``, ``generate_fixture_set``.
"""

from .model import (
    LAYOUT_IDS,
    MARKER,
    MAX_SEED,
    MAX_TRANSACTIONS,
    TEST_PASSWORD,
    GeneratorError,
    Statement,
    Transaction,
    generate_statement,
)
from .truth import (
    GroundTruthError,
    dumps_json,
    to_ground_truth,
    verify_ground_truth,
)

__all__ = [
    "LAYOUT_IDS",
    "MARKER",
    "MAX_SEED",
    "MAX_TRANSACTIONS",
    "TEST_PASSWORD",
    "GeneratorError",
    "GroundTruthError",
    "Statement",
    "Transaction",
    "dumps_json",
    "generate_statement",
    "to_ground_truth",
    "verify_ground_truth",
]
