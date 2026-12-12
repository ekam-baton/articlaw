# Project status

**Last updated:** 12 December 2026 (T-001 in review)
**Stage:** Phase 0 — docs merged (PR #1); T-001 skeleton and CI in review. No application features exist.
**Branch / commit:** `main` was a single commit on 12 Dec 2026 (LICENSE, .gitignore, README stub). The documentation PR branch is `docs/consolidation-v3.1`.
**Next task:** Owner: T-000 leftovers (licence decision D-017, repository settings O-10) and review of the T-001 PR; confirm CI is green. Then T-002.

## Maturity (labels: PLANNED, IMPLEMENTED, TESTED, WINDOWS-VALIDATED, PRODUCTION-VALIDATED)

| Area | Maturity |
|---|---|
| Documentation set (spec v3.1, task guide v2.0, AGENTS.md, decisions, backlog) | Proposed; merges with T-000 |
| Project skeleton, lint/type/test tooling, secret-scan script (T-001) | TESTED locally (9 tests); CI workflow IMPLEMENTED, not yet seen green |
| Everything else in docs/TASKS.md | PLANNED |
| Anything on the Windows machines | Nothing WINDOWS-VALIDATED |

## Completed and tested features
Skeleton and quality tooling only (T-001, pending merge); no workflow features.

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
