# Articlaw

AI-assisted automation harness for Chartered Accountant (CA) firms in India. Local-first, Python-based, with deterministic checks and mandatory human review.

> **AI interprets. Python calculates. Deterministic rules verify. Humans approve.**

## Status

**Planning baseline (12 Dec 2026). No application code exists yet.** Nothing in this repository is professionally validated, and outputs are never professionally approved automatically. Features are described in the documents below; none is claimed as implemented until PROJECT_STATUS.md says so. Maturity labels: PLANNED, IMPLEMENTED, TESTED, WINDOWS-VALIDATED, PRODUCTION-VALIDATED.

## Data policy

This repository is public. It contains synthetic data only. Never commit client documents, real or redacted-real client data, secrets, API keys, tokens, databases or model weights. Client-confidential processing is local by default; cloud use needs redaction preview, explicit per-job approval and an audit record.

## Planned scope

Seven workflows: bank statement PDF to verified Excel (first); annual reports; net worth certificates; project reports and CMA data; batch invoice extraction; GST preparation and reconciliation; preliminary trademark screening. Utilities: PDF compressor, live currency converter, multi-currency amount formatter. Optional components: OCRia-nano-1.5 via LiteParse (OCR) and Microsoft BitNet.cpp (local LLM). Articlaw must work without either.

## Where to start

| Document | Purpose |
|---|---|
| docs/MASTER_SPECIFICATION.md | Architecture, scope, security rules, roadmap (v3.1) |
| docs/IMPLEMENTATION_TASK_GUIDE.md | Sequential tasks with acceptance criteria (v2.0) |
| docs/TASKS.md | Backlog, status and claims |
| AGENTS.md | Rules every AI coding agent must follow |
| PROJECT_STATUS.md | Current state and next task |
| docs/DECISIONS.md | Architectural decisions and reasoning |
| docs/MODELS.md | Dependency, model and runtime licence register |
| docs/agent_handoff/ | Per-task handoff records and templates |
| CHANGELOG.md | Merged user-visible changes |

PDF snapshots of the specification and task guide may be attached to releases; the Markdown files are canonical.

## Development process

ChatGPT acts as architect and reviewer, Claude and Gemini as implementation agents (one agent per task), GitHub as the single source of truth, and the owner reviews and merges every change. See AGENTS.md and MS §15.

## Licence

See `LICENSE` (currently The Unlicense; the owner is reviewing this choice, see docs/DECISIONS.md D-017).

## Disclaimer

This is an engineering project, not legal or professional advice. Professional outputs remain the responsibility of the qualified professional who signs them.

## Development

Requires Python 3.11 or newer.

```
python -m pip install -e ".[dev]"
ruff check . && ruff format --check .
mypy
pytest
python scripts/secret_scan.py
```

See `AGENTS.md` for the rules every contributor and coding agent follows.
