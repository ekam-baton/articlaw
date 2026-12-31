"""W1 review and export gate (T-014, D-005).

Every row must be marked reviewed, a non-overridable BLOCKER stops the statement, and each
overridable BLOCKER needs a typed reason. Approval and export are bound to a hash of the exact
rows and findings the reviewer was shown.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from pathlib import Path

from core.audit import AuditSchemaError, check_override_reason
from core.bank.consumption import parse_job
from core.bank.models import ParseResult
from core.bank.verification import Finding, verify_parse_result
from core.export.xlsx import write_new_file, write_statement
from core.job_store import JobStore, Stage
from core.state_machine import JobState


class ReviewRefused(Exception):
    """The review or export gate refused; ``problems`` says why. No state changed."""

    def __init__(self, *problems: str) -> None:
        self.problems = problems
        super().__init__("; ".join(problems))


@dataclass(frozen=True, slots=True)
class ReviewPacket:
    job_id: str
    result: ParseResult
    findings: tuple[Finding, ...]
    sha256: str


def _sha(value: object) -> str:
    data = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(data.encode("ascii")).hexdigest()


def load_review(store: JobStore, job_id: str) -> ReviewPacket:
    """Rebuild rows and findings from the hash-verified extraction."""
    result = parse_job(store, job_id)
    if result.status != "PARSED":
        raise ReviewRefused("this statement layout is not supported")
    findings = verify_parse_result(result).findings
    digest = _sha(
        {
            "job": job_id,
            "result": result.to_dict(),
            "findings": [finding.to_dict() for finding in findings],
        }
    )
    return ReviewPacket(job_id, result, findings, digest)


def submit_review(
    store: JobStore,
    job_id: str,
    *,
    seen_sha256: str,
    reviewed_rows: Collection[int],
    reasons: Mapping[int, str],
) -> ReviewPacket:
    """Check the gate, audit it, and approve. ``reasons`` is keyed by finding index."""
    if store.get_job(job_id).state is not JobState.NEEDS_REVIEW:
        raise ReviewRefused("this job is not waiting for review")
    packet = load_review(store, job_id)
    if packet.sha256 != seen_sha256:
        raise ReviewRefused("the rows changed since the page was shown; reload and review again")
    problems: list[str] = []
    missing = [row.n for row in packet.result.rows if row.n not in reviewed_rows]
    if missing:
        problems.append(f"{len(missing)} row(s) not reviewed, first is row {missing[0]}")
    overrides: list[tuple[int, str]] = []
    for index, finding in enumerate(packet.findings):
        if finding.severity != "BLOCKER":
            continue
        where = f"row {finding.row_n}" if finding.row_n else "statement"
        if not finding.overridable:
            problems.append(f"{where}: {finding.rule_id} cannot be overridden")
            continue
        reason = reasons.get(index, "").strip()
        if not reason:
            problems.append(f"{where}: {finding.rule_id} needs a typed reason")
            continue
        try:
            overrides.append((index, check_override_reason(reason)))
        except AuditSchemaError:
            problems.append(
                f"{where}: the reason must be one short line without account or ID numbers"
            )
    if problems:
        raise ReviewRefused(*problems)
    for index, reason in overrides:
        store.record_review_event(
            job_id,
            action="review.override",
            object_hashes={
                "review_sha256": packet.sha256,
                "finding_sha256": _sha(packet.findings[index].to_dict()),
            },
            override_reason=reason,
        )
    store.record_review_event(
        job_id,
        action="review.completed",
        object_hashes={"review_sha256": packet.sha256},
    )
    store.approve_job(job_id, review_sha256=packet.sha256, key=f"approve-{packet.sha256[:32]}")
    return packet


def export_approved(store: JobStore, job_id: str, output: Path) -> Path:
    """Write the workbook and its manifest for an APPROVED job, then mark it EXPORTED."""
    if store.get_job(job_id).state is not JobState.APPROVED:
        raise ReviewRefused("export requires an approved job")
    packet = load_review(store, job_id)
    if not store.has_completed_review(job_id, packet.sha256):
        raise ReviewRefused("the approved review does not match these rows")
    manifest = output.with_name(output.name + ".manifest.json")
    if output.exists() or manifest.exists():
        raise ReviewRefused("the output file already exists; choose another name")
    data = write_statement(packet.result.rows, output)
    created = [output]  # only files this call made are ever removed
    try:
        file_sha = hashlib.sha256(data).hexdigest()
        body = {
            "job_id": job_id,
            "input_sha256": packet.result.input_sha256,
            "review_sha256": packet.sha256,
            "xlsx_sha256": file_sha,
            "layout": packet.result.layout_id,
            "rows": len(packet.result.rows),
            "finding_rule_versions": sorted({f.rule_version for f in packet.findings}),
        }
        write_new_file(manifest, (json.dumps(body, indent=2, sort_keys=True) + "\n").encode())
        created.append(manifest)
        store.record_review_event(
            job_id,
            action="export.written",
            object_hashes={"review_sha256": packet.sha256, "xlsx_sha256": file_sha},
        )
        store.advance_stage(job_id, Stage.EXPORT, key=f"export-{file_sha[:32]}", actor="owner")
    except BaseException as exc:
        # An error while confirming can follow a committed transition: keep those files.
        if store.get_job(job_id).state is not JobState.EXPORTED:
            for path in created:
                path.unlink(missing_ok=True)
        if not isinstance(exc, Exception):
            raise
        raise ReviewRefused("the export failed and nothing was exported; try again") from None
    return manifest
