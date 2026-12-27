"""Shared helpers for the T-008 tests. Synthetic data only."""

from __future__ import annotations

import io
from pathlib import Path

import pypdf

from core.audit import AuditLog
from core.ingest.limits import InboxPolicy, IngestConfig, IngestLimits
from core.job_store import JobStore
from tests.support import hostile_pdf as hp
from tests.support.job_fixtures import make_store

USER_PHRASE = "canary-pw-7f3a91"  # documented synthetic password, also the leak canary
ALGORITHMS = ("RC4-40", "RC4-128", "AES-128", "AES-256-R5", "AES-256")
LABELS = {
    "RC4-40": "rc4-40",
    "RC4-128": "rc4-128",
    "AES-128": "aes-128",
    "AES-256-R5": "aes-256",
    "AES-256": "aes-256",
}


def policy(**changes: int) -> InboxPolicy:
    values = {
        "max_total_bytes": 10_000_000,
        "max_pending": 5,
        "abandoned_after_s": 1000,
        "partial_after_s": 100,
    }
    values.update(changes)
    return InboxPolicy(**values)


def make_config(root: Path, *, limits: IngestLimits | None = None, **inbox: int) -> IngestConfig:
    return IngestConfig(root, policy(**inbox), limits or IngestLimits())


def workspace(root: Path, **kwargs: object) -> tuple[JobStore, AuditLog, IngestConfig]:
    store, audit = make_store(root, **kwargs)  # type: ignore[arg-type]
    return store, audit, make_config(root)


def new_job(store: JobStore, key: str = "k1") -> str:
    return store.create_job(key=key, actor="owner").job_id


def pdf(pages: int = 1) -> bytes:
    return hp.classic(hp.base_objects(pages))


def encrypted_pdf(algorithm: str, pages: int = 2, phrase: str = USER_PHRASE) -> bytes:
    writer = pypdf.PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(100, 100)
    writer.add_metadata({"/Title": "synthetic-title"})
    writer.encrypt(phrase, "synthetic-owner", algorithm=algorithm)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def job_files(root: Path, job_id: str) -> list[str]:
    base = root / "jobs" / job_id
    return sorted(str(p.relative_to(base)) for p in base.rglob("*") if p.is_file())


def rejections(audit: AuditLog) -> list[dict[str, str]]:
    return [
        dict(e.object_hashes) for e in audit.iter_entries().entries if e.action == "ingest.rejected"
    ]
