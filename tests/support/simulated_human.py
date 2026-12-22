"""Test-only stand-in for a human approval (T-006A). Lives under tests/ and is never imported by
core. It writes the APPROVED row and its audit events itself, with its own copy of the hashing, so
the production store keeps no approval path. Real approval is the review interface task (T-014).
"""

from __future__ import annotations

import hashlib
import secrets
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from core.audit import GENESIS_HASH, AuditLog


def _digest(domain: str, *parts: str) -> str:
    return hashlib.sha256(
        ("articlaw-" + domain + "-v1\n" + "\n".join(parts)).encode("utf-8")
    ).hexdigest()


def approve(db_path: Path, audit: AuditLog, job_id: str, raw_key: str = "human-approve") -> None:
    """Move a NEEDS_REVIEW job to APPROVED as actor ``system`` (the only path to APPROVED)."""
    conn = sqlite3.connect(db_path, isolation_level=None, timeout=5.0)
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        conn.execute("BEGIN IMMEDIATE")
        job = conn.execute("SELECT state, n FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        assert job is not None and job[0] == "NEEDS_REVIEW", "job is not awaiting approval"
        n = int(job[1]) + 1
        head_row = conn.execute(
            "SELECT audit_entry_hash FROM job_transitions ORDER BY audit_seq DESC LIMIT 1"
        ).fetchone()
        head = GENESIS_HASH if head_row is None else head_row[0]
        idem = _digest("idem", job_id, raw_key)
        request = _digest("req", job_id, "APPROVED", "", "system")
        intent = secrets.token_hex(32)
        entry = audit.append(
            {
                "actor": "system",
                "action": "job.transition.approved",
                "job_id": job_id,
                "object_hashes": {
                    "idem": idem,
                    "request": request,
                    "lastc": head,
                    "intent": intent,
                },
                "outcome": "ok",
            }
        )
        now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        conn.execute(
            "INSERT INTO job_transitions (job_id, n, from_state, to_state, reason, actor, idem,"
            " request, base, intent, audit_seq, audit_entry_hash, conf_state, committed_at)"
            " VALUES (?, ?, 'NEEDS_REVIEW', 'APPROVED', NULL, 'system', ?, ?, ?, ?, ?, ?, 1, ?)",
            (job_id, n, idem, request, head, intent, entry.seq, entry.entry_hash, now),
        )
        conn.execute(
            "UPDATE jobs SET state = 'APPROVED', failed_from = NULL, last_reason = NULL,"
            " last_idem = ?, n = ? WHERE job_id = ?",
            (idem, n, job_id),
        )
        audit.append(
            {
                "actor": "system",
                "action": "job.store.committed",
                "job_id": job_id,
                "object_hashes": {"committed_entry": entry.entry_hash},
                "outcome": "ok",
            }
        )
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()
