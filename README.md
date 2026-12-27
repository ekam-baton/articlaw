# Articlaw

AI-assisted automation harness for Chartered Accountant (CA) firms in India. Local-first, Python-based, with deterministic checks and mandatory human review.

> **AI interprets. Python calculates. Deterministic rules verify. Humans approve.**

## Status

**Early foundation (27 Dec 2026). No workflow is implemented yet.** Nothing in this repository is professionally validated, and outputs are never professionally approved automatically. Maturity labels: PLANNED, IMPLEMENTED, TESTED, WINDOWS-VALIDATED, PRODUCTION-VALIDATED. PROJECT_STATUS.md is the authority on what exists; nothing is claimed as implemented until it says so.

| Implemented and tested | Notes |
|---|---|
| Package skeleton, lint, type check, tests, CI, secret-scan script (T-001) | CI runs on Python 3.11 and 3.13. Nothing is WINDOWS-VALIDATED. |
| Decimal money module `core/money.py` (T-002) | Unit-tested; source review reported no blocking defect (owner-reported). Not PRODUCTION-VALIDATED. |
| Job state machine (T-003) | Unit-tested. |
| Audit log with hash chain (T-004) | Unit-tested; source review CONDITIONAL PASS (owner-reported); external head export and Windows validation outstanding. |
| Sensitivity classes and policy gate (T-005) | Unit-tested; source review PASS with documented limitations (owner-reported), including in-memory approval tracking. |
| Job store core (T-006A): SQLite store, migrations, audit-first writer, reconciliation, synchronous dummy pipeline | Tested on Linux; independent R3 source review PASS (owner-reported). The dummy pipeline moves synthetic jobs through the states and stops at review; there is no production approval path and nothing reads a real document. Worker, file lock and maintenance mode (T-006B) are not built. Not WINDOWS-VALIDATED, not PRODUCTION-VALIDATED. |
| Safe PDF ingestion library `core/ingest/` (T-008) | Not yet merged (PR #30). Tested on Linux; independent R3 review recorded; awaiting the owner's merge. Validates and stages a PDF for an existing job; no user interface or text extraction. The probe is not a sandbox. Not WINDOWS-VALIDATED, not PRODUCTION-VALIDATED. |
| Synthetic bank statement fixture generator (T-007) | Tested on Linux. Produces fictional statements (digital, scanned and password-protected PDFs with ground truth) for later parser tests; evaluation-only dependencies in the optional `eval` extra. |

This is tested infrastructure only. No user-facing CA workflow (document upload, extraction, verification, review screen or export) exists, and none is production-ready.

Everything else described in this repository (all seven workflows, the job worker and file lock, the OCR and LLM layers, review UI, Telegram intake, utilities, external agent access) is **PLANNED**: specified in the documents below, with no code yet.

## Product direction (broader direction proposed; initial MCP restrictions owner-approved)

Articlaw is, and stays, an independent standalone CA automation harness: its own dashboard, job management, workflows, provider integrations and Python core. Additionally, its CA capabilities are planned to be reachable by external agent platforms (Google ADK, Microsoft Agent Framework, Claude and other compatible agents) through one shared core, with MCP as the preferred interface and native adapters only where genuinely justified. External agents must not bypass validation, privacy, policy, audit, approval or export controls, and Articlaw remains the source of truth for job state, evidence and results. None of this is implemented. **The broader external-agent direction (D-039 to D-041) remains PROPOSED and is not accepted.** What the owner did approve on 19 Dec 2026 is only the conservative restrictions for the initial MCP design (D-044): local transport only, no publicly exposed server, job status and approved summaries only, no client data returned, no approval or export-approval operations (D-044). The job store was split into two sequential tasks: T-006A (store; merged and tested) and T-006B (worker with a single-worker file lock; not started). See MS §20, D-044 (approved restrictions), D-039 to D-041 (proposed direction) and the separate task track T-033 to T-037, which does not block the first workflow.

## Data policy

This repository is public. It contains synthetic data only. Never commit client documents, real or redacted-real client data, secrets, API keys, tokens, databases or model weights. Client-confidential processing is local by default; cloud use needs redaction preview, explicit per-job approval and an audit record.

## Planned scope (not yet built)

Seven workflows: bank statement PDF to verified Excel (first); annual reports; net worth certificates; project reports and CMA data; batch invoice extraction; GST preparation and reconciliation; preliminary trademark screening. Utilities: PDF compressor, live currency converter, multi-currency amount formatter. Optional components: OCRia-nano-1.5 via LiteParse (OCR) and Microsoft BitNet.cpp (local LLM). Articlaw must work without either.

## Where to start

| Document | Purpose |
|---|---|
| docs/MASTER_SPECIFICATION.md | Architecture, scope, security rules, roadmap (v3.2 draft) |
| docs/IMPLEMENTATION_TASK_GUIDE.md | Sequential tasks with acceptance criteria (v2.1 draft) |
| docs/TASKS.md | Backlog, status and claims |
| AGENTS.md | Rules every AI coding agent must follow |
| PROJECT_STATUS.md | Current state and next task |
| docs/DECISIONS.md | Architectural decisions and reasoning (proposed versus accepted) |
| docs/design/ | Proposed design records, e.g. T-006 job store (not accepted until the owner says so) |
| docs/MODELS.md | Dependency, model and runtime licence register |
| docs/agent_handoff/ | Per-task handoff records and templates |
| CHANGELOG.md | Merged user-visible changes |

PDF snapshots of the specification and task guide may be attached to releases; the Markdown files are canonical.

## Development process

ChatGPT acts as architect and reviewer, Claude and Gemini as implementation agents (one agent per task; the v3.2 draft proposes Claude as the implementation agent and Gemini for independent review only), GitHub as the single source of truth, and the owner reviews and merges every change. See AGENTS.md and MS §15.

## Licence

See `LICENSE` (currently The Unlicense; the owner is reviewing this choice, see docs/DECISIONS.md D-017).

## Disclaimer

This is an engineering project, not legal or professional advice. Professional outputs remain the responsibility of the qualified professional who signs them.

## Development

Requires Python 3.11 or newer. To continue work from any device or chat, follow docs/RESUME.md.

```
python -m pip install -e ".[dev]"
ruff check . && ruff format --check .
mypy
pytest
python scripts/secret_scan.py
```

See `AGENTS.md` for the rules every contributor and coding agent follows.
