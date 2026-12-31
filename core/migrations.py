"""SQLite schema migrations (T-006A, design record section 3.3).

One registry, ``MIGRATIONS``, is the only source of schema versions. Each version is unique,
strictly increasing and immutable once merged: a merged migration is never renumbered, edited
to change its effect, reused or deleted; a correction is a new migration with a new version.
No task fixes a version number in advance; a PR takes the next free version from this registry.

The runner fails closed:

- a registry with a duplicate or non-increasing version is rejected before anything runs;
- every applied migration is recorded with a SHA-256 of its statements; a recorded version whose
  hash differs from the registry, or that is missing from the registry (a database newer than
  this code), refuses to start;
- each migration runs in its own ``BEGIN IMMEDIATE`` transaction together with its bookkeeping
  row, so a failure leaves nothing half applied.

Statements are plain SQL with no parameters and no content. Money and documents never appear.
"""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

__all__ = [
    "MIGRATIONS",
    "Migration",
    "MigrationError",
    "apply_migrations",
    "migration_hash",
    "validate_registry",
]

_STATES: Final = (
    "CREATED",
    "INGESTED",
    "EXTRACTED",
    "VERIFIED",
    "NEEDS_REVIEW",
    "APPROVED",
    "EXPORTED",
    "FAILED",
    "CANCELLED",
    "SUPERSEDED",
)
_REASONS: Final = (
    "stage_error",
    "worker_interrupted",
    "retry_requested",
    "cancelled_by_owner",
    "cancelled_by_system",
)
_ACTORS: Final = ("worker", "owner", "system")
_STAGES: Final = ("ingest", "extract", "verify", "review_ready", "export")
_ENCRYPTIONS: Final = ("none", "rc4-40", "rc4-128", "aes-128", "aes-256")


def _in(values: Sequence[str]) -> str:
    return ", ".join(f"'{v}'" for v in values)  # fixed constants above, never user input


class MigrationError(Exception):
    """The migration registry or the recorded history is unsafe. Never echoes SQL or content."""


@dataclass(frozen=True, slots=True)
class Migration:
    version: int
    name: str
    statements: tuple[str, ...]


def migration_hash(migration: Migration) -> str:
    return hashlib.sha256("\n;\n".join(migration.statements).encode("utf-8")).hexdigest()


_HASH64 = "length({c}) = 64 AND {c} NOT GLOB '*[^0-9a-f]*'"


def _hash_check(column: str) -> str:
    return _HASH64.format(c=column)


MIGRATIONS: Final[tuple[Migration, ...]] = (
    Migration(
        version=1,
        name="initial_job_store",
        statements=(
            f"""CREATE TABLE jobs (
                job_id TEXT PRIMARY KEY,
                state TEXT NOT NULL CHECK (state IN ({_in(_STATES)})),
                retries INTEGER NOT NULL CHECK (retries BETWEEN 0 AND 3),
                failed_from TEXT CHECK (failed_from IS NULL OR failed_from IN ({_in(_STATES)})),
                last_reason TEXT CHECK (last_reason IS NULL OR last_reason IN ({_in(_REASONS)})),
                last_idem TEXT NOT NULL CHECK ({_hash_check("last_idem")}),
                n INTEGER NOT NULL CHECK (n >= 1)
            )""",
            f"""CREATE TABLE job_transitions (
                job_id TEXT NOT NULL REFERENCES jobs(job_id),
                n INTEGER NOT NULL CHECK (n >= 1),
                from_state TEXT CHECK (from_state IS NULL OR from_state IN ({_in(_STATES)})),
                to_state TEXT NOT NULL CHECK (to_state IN ({_in(_STATES)})),
                reason TEXT CHECK (reason IS NULL OR reason IN ({_in(_REASONS)})),
                actor TEXT NOT NULL CHECK (actor IN ({_in(_ACTORS)})),
                idem TEXT NOT NULL CHECK ({_hash_check("idem")}),
                request TEXT NOT NULL CHECK ({_hash_check("request")}),
                base TEXT NOT NULL CHECK ({_hash_check("base")}),
                intent TEXT NOT NULL CHECK ({_hash_check("intent")}),
                audit_seq INTEGER NOT NULL CHECK (audit_seq >= 0),
                audit_entry_hash TEXT NOT NULL CHECK ({_hash_check("audit_entry_hash")}),
                conf_state INTEGER NOT NULL CHECK (conf_state IN (0, 1)),
                committed_at TEXT NOT NULL,
                PRIMARY KEY (job_id, n),
                UNIQUE (job_id, idem),
                UNIQUE (audit_seq),
                UNIQUE (audit_entry_hash)
            )""",
            f"""CREATE TABLE checkpoints (
                job_id TEXT NOT NULL,
                transition_n INTEGER NOT NULL,
                stage TEXT NOT NULL CHECK (stage IN ({_in(_STAGES)})),
                committed_at TEXT NOT NULL,
                PRIMARY KEY (job_id, transition_n),
                FOREIGN KEY (job_id, transition_n) REFERENCES job_transitions(job_id, n)
            )""",
            f"""CREATE TABLE pending_ops (
                intent TEXT PRIMARY KEY CHECK ({_hash_check("intent")}),
                base TEXT NOT NULL CHECK ({_hash_check("base")}),
                job_id TEXT NOT NULL,
                created_at TEXT NOT NULL
            )""",
        ),
    ),
    Migration(
        version=2,
        name="job_inputs",
        statements=(
            f"""CREATE TABLE job_inputs (
                    job_id TEXT PRIMARY KEY REFERENCES jobs(job_id),
                    input_sha256 TEXT NOT NULL CHECK ({_hash_check("input_sha256")}),
                    size_bytes INTEGER NOT NULL CHECK (size_bytes BETWEEN 1 AND 262144000),
                    page_count INTEGER NOT NULL CHECK (page_count BETWEEN 1 AND 1000),
                    encrypted INTEGER NOT NULL CHECK (encrypted IN (0, 1)),
                    encryption TEXT NOT NULL CHECK (encryption IN ({_in(_ENCRYPTIONS)})),
                    sensitivity TEXT NOT NULL CHECK (sensitivity = 'client_confidential'),
                    layout_version INTEGER NOT NULL CHECK (layout_version = 1),
                    commitment TEXT NOT NULL CHECK ({_hash_check("commitment")})
                )""",
        ),
    ),
    Migration(
        version=3,
        name="t009_extraction_pages_payload",
        statements=(
            "ALTER TABLE job_transitions ADD COLUMN pages_sha256 TEXT",
            "ALTER TABLE job_transitions ADD COLUMN payload_sha256 TEXT",
            """CREATE TABLE job_pages (
                    job_id TEXT NOT NULL REFERENCES jobs(job_id),
                    page INTEGER NOT NULL CHECK (page BETWEEN 1 AND 1000),
                    decision TEXT NOT NULL CHECK (decision IN ('NATIVE', 'OCR', 'UNUSABLE')),
                    reason_code TEXT NOT NULL CHECK (length(reason_code) BETWEEN 1 AND 128),
                    page_width REAL NOT NULL CHECK (page_width > 0),
                    page_height REAL NOT NULL CHECK (page_height > 0),
                    rotation INTEGER NOT NULL CHECK (rotation IN (0, 90, 180, 270)),
                    PRIMARY KEY (job_id, page),
                    FOREIGN KEY (job_id) REFERENCES jobs(job_id)
                )""",
            f"""CREATE TABLE job_payloads (
                    job_id TEXT PRIMARY KEY REFERENCES jobs(job_id),
                    input_sha256 TEXT NOT NULL CHECK ({_hash_check("input_sha256")}),
                    page_count INTEGER NOT NULL CHECK (page_count BETWEEN 1 AND 1000),
                    payload_sha256 TEXT NOT NULL CHECK ({_hash_check("payload_sha256")}),
                    payload BLOB NOT NULL CHECK (length(payload) > 0),
                    created_at TEXT NOT NULL
                )""",
        ),
    ),
    Migration(
        version=4,
        name="ocr_failure_records",
        statements=(
            f"""CREATE TABLE job_ocr_failures (
                    failure_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id TEXT NOT NULL REFERENCES jobs(job_id),
                    payload_sha256 TEXT NOT NULL CHECK ({_hash_check("payload_sha256")}),
                    page_number INTEGER CHECK (
                        page_number IS NULL OR page_number BETWEEN 1 AND 1000
                    ),
                    reason_code TEXT NOT NULL CHECK (length(reason_code) BETWEEN 1 AND 128),
                    engine_id TEXT CHECK (engine_id IS NULL OR length(engine_id) BETWEEN 1 AND 128),
                    install_hint TEXT CHECK (
                        install_hint IS NULL OR length(install_hint) BETWEEN 1 AND 1024
                    ),
                    availability TEXT CHECK (
                        availability IS NULL OR availability IN (
                            'INSTALLED', 'MODEL_MISSING', 'NOT_INSTALLED', 'UNSUPPORTED'
                        )
                    ),
                    created_at TEXT NOT NULL
                )""",
            "CREATE INDEX job_ocr_failures_job_idx ON job_ocr_failures(job_id, created_at DESC)",
        ),
    ),
    Migration(
        version=5,
        name="maintenance",
        statements=(
            """CREATE TABLE maintenance (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                entered_at TEXT NOT NULL
            )""",
        ),
    ),
)


def validate_registry(migrations: Sequence[Migration]) -> None:
    """Reject a registry with a duplicate, non-increasing or non-positive version."""
    previous = 0
    for migration in migrations:
        if isinstance(migration.version, bool) or not isinstance(migration.version, int):
            raise MigrationError("migration version must be an integer")
        if migration.version <= previous:
            raise MigrationError("migration versions must be unique and strictly increasing")
        if not migration.statements:
            raise MigrationError("a migration needs at least one statement")
        previous = migration.version


def apply_migrations(
    conn: sqlite3.Connection,
    migrations: Sequence[Migration] = MIGRATIONS,
    *,
    now: str,
) -> int:
    """Bring the database to the latest version and return it. Idempotent; fails closed.

    ``conn`` must be in autocommit mode (``isolation_level=None``). ``now`` is the timestamp
    recorded for newly applied migrations (injected so tests control the clock).
    """
    validate_registry(migrations)
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS schema_migrations (
                version INTEGER PRIMARY KEY CHECK (version >= 1),
                name TEXT NOT NULL,
                sql_hash TEXT NOT NULL,
                applied_at TEXT NOT NULL
            )"""
        )
        rows = conn.execute("SELECT version, sql_hash FROM schema_migrations").fetchall()
        recorded = {row[0]: row[1] for row in rows}
        by_version = {m.version: m for m in migrations}
        for version, recorded_hash in recorded.items():
            known = by_version.get(version)
            if known is None:
                raise MigrationError("database has a migration this code does not know")
            if migration_hash(known) != recorded_hash:
                raise MigrationError("an applied migration was changed after it was applied")
        # Applied versions must be a prefix of the registry: no gaps, nothing out of order.
        applied_in_order = [m.version for m in migrations if m.version in recorded]
        if applied_in_order != [m.version for m in migrations][: len(applied_in_order)]:
            raise MigrationError("applied migrations are not a prefix of the registry")
        for migration in migrations:
            if migration.version in recorded:
                continue
            for statement in migration.statements:
                conn.execute(statement)
            conn.execute(
                "INSERT INTO schema_migrations (version, name, sql_hash, applied_at)"
                " VALUES (?, ?, ?, ?)",
                (migration.version, migration.name, migration_hash(migration), now),
            )
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    return migrations[-1].version if migrations else 0
