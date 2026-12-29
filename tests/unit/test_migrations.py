from __future__ import annotations

import sqlite3

import pytest

from core.migrations import (
    MIGRATIONS,
    Migration,
    MigrationError,
    apply_migrations,
    migration_hash,
    validate_registry,
)

NOW = "2026-12-19T09:00:00.000000Z"


def conn() -> sqlite3.Connection:
    return sqlite3.connect(":memory:", isolation_level=None)


def versions(c: sqlite3.Connection) -> list[int]:
    return [r[0] for r in c.execute("SELECT version FROM schema_migrations ORDER BY version")]


def test_applies_from_empty_and_is_idempotent() -> None:
    c = conn()
    assert apply_migrations(c, now=NOW) == MIGRATIONS[-1].version
    assert apply_migrations(c, now=NOW) == MIGRATIONS[-1].version
    assert versions(c) == [m.version for m in MIGRATIONS]
    tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"jobs", "job_transitions", "checkpoints", "pending_ops", "schema_migrations"} <= tables


def test_registry_versions_are_unique_ordered_and_positive() -> None:
    validate_registry(MIGRATIONS)
    assert [m.version for m in MIGRATIONS] == sorted({m.version for m in MIGRATIONS})
    assert MIGRATIONS[0].version >= 1


@pytest.mark.parametrize("bad", [[1, 1], [2, 1], [0], [1, 3, 2]])
def test_duplicate_or_non_increasing_versions_are_rejected(bad: list[int]) -> None:
    registry = tuple(Migration(v, f"m{v}", ("SELECT 1",)) for v in bad)
    with pytest.raises(MigrationError):
        validate_registry(registry)
    with pytest.raises(MigrationError):
        apply_migrations(conn(), registry, now=NOW)


def test_later_migration_applies_on_top_without_renumbering() -> None:
    c = conn()
    apply_migrations(c, now=NOW)
    extra = Migration(MIGRATIONS[-1].version + 1, "extra", ("CREATE TABLE extra (x INTEGER)",))
    assert apply_migrations(c, (*MIGRATIONS, extra), now=NOW) == extra.version
    assert versions(c) == [*(m.version for m in MIGRATIONS), extra.version]


def test_changed_applied_migration_fails_closed() -> None:
    c = conn()
    apply_migrations(c, now=NOW)
    changed = (Migration(MIGRATIONS[0].version, MIGRATIONS[0].name, ("SELECT 1",)),)
    assert migration_hash(changed[0]) != migration_hash(MIGRATIONS[0])
    with pytest.raises(MigrationError, match="changed"):
        apply_migrations(c, changed, now=NOW)


def test_database_newer_than_code_fails_closed() -> None:
    c = conn()
    extra = Migration(MIGRATIONS[-1].version + 1, "extra", ("CREATE TABLE extra (x INTEGER)",))
    apply_migrations(c, (*MIGRATIONS, extra), now=NOW)
    with pytest.raises(MigrationError, match="does not know"):
        apply_migrations(c, MIGRATIONS, now=NOW)


def test_failed_migration_leaves_nothing_half_applied() -> None:
    c = conn()
    broken = (Migration(1, "broken", ("CREATE TABLE ok_table (x INTEGER)", "NOT VALID SQL")),)
    with pytest.raises(sqlite3.Error):
        apply_migrations(c, broken, now=NOW)
    assert not c.in_transaction
    tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "ok_table" not in tables


def test_ocr_failure_migration_upgrades_a_version_three_database() -> None:
    c = conn()
    apply_migrations(c, MIGRATIONS[:3], now=NOW)
    tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "job_ocr_failures" not in tables
    assert apply_migrations(c, now=NOW) == MIGRATIONS[-1].version
    assert versions(c) == [m.version for m in MIGRATIONS]
    tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "job_ocr_failures" in tables
