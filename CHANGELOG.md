# Changelog

Records merged, user-visible changes only. Format: newest first. Maintained by the owner at merge time.

## Unreleased
- T-003: job state machine `core/state_machine.py` (explicit transition table, bounded retries, idempotency keys, APPROVED only from NEEDS_REVIEW). Proposed decisions D-023 to D-029 are in the T-003 handoff.
- T-002: decimal money module `core/money.py` (exact parsing, explicit-policy rounding, Indian grouping, JSON string serialisation). Independent review pending. Hardening PR adds exact negation regardless of decimal context and stricter input rules; `total()` is now order-independent and exact, and zeros with positive exponents are canonicalised (follow-up branch, pending review).
- T-001: package skeleton, ruff, mypy, pytest, import-boundary test, secret-scan script and GitHub Actions CI.
- docs: RESUME.md session start and handoff protocol.
- Documentation: consolidated Master Specification v3.1 and Implementation Task Guide v2.0; AGENTS.md, PROJECT_STATUS.md, docs/DECISIONS.md, docs/TASKS.md, docs/MODELS.md and agent handoff templates; `.gitignore` hardening. No workflow features exist yet.
