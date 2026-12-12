# Project status

**Last updated:** 12 December 2026 (T-002 in review)
**Stage:** Phase 1 started — docs (PR #1), skeleton and CI (T-001), RESUME.md merged; T-002 money module in review. No workflow features exist.
**Branch / commit:** `main`; active task branch `task/T-002-decimal-money`. Session start/resume protocol: docs/RESUME.md.
**Next task:** Owner: independent second-AI review and merge of T-002; T-000 leftovers (licence decision D-017, repository settings O-10) are still open. Then T-003 or T-004 (T-007 and T-027 are also unblocked).

## Maturity (labels: PLANNED, IMPLEMENTED, TESTED, WINDOWS-VALIDATED, PRODUCTION-VALIDATED)

| Area | Maturity |
|---|---|
| Documentation set (spec v3.1, task guide v2.0, AGENTS.md, decisions, backlog) | Proposed; merges with T-000 |
| Project skeleton, lint/type/test tooling, secret-scan script (T-001) | TESTED (CI green on GitHub, Python 3.11 and 3.13) |
| Decimal money module `core/money.py` (T-002) | TESTED (128 tests); awaiting independent R3 review |
| Everything else in docs/TASKS.md | PLANNED |
| Anything on the Windows machines | Nothing WINDOWS-VALIDATED |

## Completed and tested features
Skeleton and quality tooling (T-001, merged); decimal money module (T-002, in review). No workflow features.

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
