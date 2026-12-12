# Project status

**Last updated:** 12 December 2026 (documentation revision; not yet merged)
**Stage:** Phase 0 — planning baseline. No application code exists.
**Branch / commit:** `main` was a single commit on 12 Dec 2026 (LICENSE, .gitignore, README stub). The documentation PR branch is `docs/consolidation-v3.1`.
**Next task:** T-000 (owner review and merge of the docs PR, licence decision D-017, repository settings), then T-001.

## Maturity (labels: PLANNED, IMPLEMENTED, TESTED, WINDOWS-VALIDATED, PRODUCTION-VALIDATED)

| Area | Maturity |
|---|---|
| Documentation set (spec v3.1, task guide v2.0, AGENTS.md, decisions, backlog) | Proposed; merges with T-000 |
| Everything else in docs/TASKS.md | PLANNED |
| Anything on the Windows machines | Nothing WINDOWS-VALIDATED |

## Completed and tested features
None.

## Known bugs / risks
- `LICENSE` is The Unlicense; not yet a deliberate decision (D-017, O-01).
- `.gitignore` is the generic Python template; it does not yet ignore `workspace/`, `data/`, `*.sqlite3`, `.env.*`, model files (T-000).
- Repository protections (branch protection, secret scanning, push protection) are unverified (O-10).
- Upstream interfaces for LiteParse/OCRia and BitNet.cpp are documented but unverified by running software (MS Appendix E).

## Open questions
O-01 to O-12 in MS §19.

## W1 evaluation progress
Synthetic fixtures: 0 of the 30 required for the acceptance gate.

## Update rules
Updated in the last commit of a task PR when no other implementation PR is open; otherwise by the owner after merge. Do not overstate maturity.
