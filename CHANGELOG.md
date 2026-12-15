# Changelog

Records merged, user-visible changes only. Format: newest first. Maintained by the owner at merge time.

## Unreleased
- T-005: policy gate `core/policy.py` and heuristic redaction `core/redaction.py` (sensitivity classes, fail-closed routing, payload-bound approvals that expire, loopback check for LOCAL providers, audited decisions). Merged in PR #11; the independent review rejected it. Remediation (PR #12 was merged into the T-004 branch, so it ships through `task/T-005-policy-gate-v2`): preview of exact content and destination, audited approval and transfer, no local-to-cloud fallback, deterministic/heuristic/listed-term detection, provider registry (locality is never caller-supplied), audited `Authorisation` capability, sealed redaction results bound to the approved hash, approval expiry and single use, stronger redaction warning. Owner accepted D-033, D-035, D-037 (recorded in docs/DECISIONS.md). Re-review pending.
- T-004: audit log `core/audit.py` (hash-chained append-only JSON Lines, allowlisted events, tamper detection, head export, audited verification). The independent review rejected the merged append path; remediation in PR #13: every append verifies the whole chain, verification is read-only, head export file helpers and a launch check were added. Merged in PR #13; owner accepted the audit-failure reporting approach as D-038. Re-review pending.
- T-003: job state machine `core/state_machine.py` (explicit transition table, bounded retries, idempotency keys, APPROVED only from NEEDS_REVIEW). Proposed decisions D-023 to D-029 are in the T-003 handoff.
- Process: 90% safe-landing protocol (AGENTS.md, docs/RESUME.md, handoff template) so unfinished work is pushed and handed off before an account's usage runs out.
- T-002: decimal money module `core/money.py` (exact parsing, explicit-policy rounding, Indian grouping, JSON string serialisation), with hardening: exact negation, order-independent exact `total()`, canonical zeros. Independent review pending.
- T-001: package skeleton, ruff, mypy, pytest, import-boundary test, secret-scan script and GitHub Actions CI.
- docs: RESUME.md session start and handoff protocol.
- Documentation: consolidated Master Specification v3.1 and Implementation Task Guide v2.0; AGENTS.md, PROJECT_STATUS.md, docs/DECISIONS.md, docs/TASKS.md, docs/MODELS.md and agent handoff templates; `.gitignore` hardening. No workflow features exist yet.
