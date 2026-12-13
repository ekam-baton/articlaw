# Project status

**Last updated:** 13 December 2026 (total() and zero-exponent follow-up)
**Stage:** Phase 1 (foundation). Docs, skeleton and CI, resume protocol and the decimal money module are merged. No workflow features exist.
**Branch / commit:** `main` at merge commit 78f280f (PR #5). **`main` does not yet contain the `total()` order-independence fix or the zero-exponent handling**; both are in the follow-up branch `task/T-002-total-and-zero-exponent` (R3, awaiting independent review and merge).
**Next task:** Owner: (1) independent review of `core/money.py` (ChatGPT) and of the follow-up PR from `task/T-002-total-and-zero-exponent`; (2) T-000 leftovers: licence decision D-017 and repository protections (see below). Then T-003 (state machine) or T-004 (audit log, R3). T-007 and T-027 are also unblocked. Session start protocol: docs/RESUME.md.

## Maturity (labels: PLANNED, IMPLEMENTED, TESTED, WINDOWS-VALIDATED, PRODUCTION-VALIDATED)

| Area | Maturity | Evidence |
|---|---|---|
| Documentation set (spec v3.1, task guide v2.0, AGENTS.md, decisions, backlog, RESUME.md) | Merged (PRs #1, #3) | Owner merged |
| Package skeleton, ruff, mypy, pytest, import-boundary test, secret-scan script, CI (T-001) | TESTED | PR #2 merged; CI green on `main`: quality jobs on Python 3.11 and 3.13 plus `core-without-optional-deps` |
| Decimal money module `core/money.py` (T-002) | TESTED, **not independently reviewed** | `main`: 170 tests (PR #5). Follow-up branch: 211 passed, 1 skipped locally on Python 3.13 (skip: optional Hypothesis not installed). R3 second-AI review (ChatGPT) pending; do not treat as approved |
| Everything else in docs/TASKS.md | PLANNED | No code |
| Anything on the Windows machines | Nothing WINDOWS-VALIDATED | T-020 |

## Completed and tested features
Quality tooling and CI (T-001) and the decimal money module (T-002). No user-facing workflow exists.

## Repository state, verified 12 Dec 2026 (read-only API queries)
- `.gitignore`: hardened block present (verified with `git check-ignore`: workspace/, data/, *.sqlite3, .env.* except .env.example, model weights, secrets/, *.pem ignored; synthetic fixture PDFs/XLSX not ignored).
- Repository is public. GitHub secret scanning: **enabled**. Push protection: **enabled**. Dependabot security updates: disabled. Secret-scanning non-provider patterns and validity checks: disabled.
- Branch protection on `main`: **none** (API returns "Branch not protected"). Rulesets: **none**. Required pull requests are therefore not enforced by GitHub. Owner decision (O-10).
- GitHub Actions settings (default workflow permissions, fork-PR approval): not readable from the agent's session; owner to check.
- Licence: `LICENSE` is still The Unlicense (D-017 OPEN, owner decision).

## Known bugs / risks
- Licence not yet a deliberate decision (D-017, O-01).
- No branch protection or ruleset on `main` (O-10).
- Dev dependencies are pinned by exact version but not hash-locked (needs network to generate hashes; separate task).
- GitHub Actions are pinned to version tags (`@v4`, `@v5`), not commit SHAs. The agent session cannot resolve SHAs for third-party repositories; owner or a task with network access should pin them.
- The secret scanner (`scripts/secret_scan.py`) is regex-based and scans current tracked files only. A one-off scan of all 10 commits on 12 Dec 2026 found one hit: a dummy string in the test file at commit d2756c8 (a false positive, renamed in the next commit). Any future history-scanning CI step must allow-list that commit. GitHub secret scanning (enabled) covers server-side history.
- No Windows validation yet (T-020). Minimum Python 3.11 is an unvalidated choice for the Windows machines.
- Upstream interfaces for LiteParse/OCRia and BitNet.cpp are documented but unverified by running software (MS Appendix E).
- Proposed decisions from T-001 and T-002 handoffs (min Python 3.11; in-repo secret scan; hash lockfile follow-up; money bounds; Dr/Cr handling in parsers; explicit-policy-only rounding) are not yet in docs/DECISIONS.md. Owner to accept or reject.

## Open questions
O-01 to O-12 in MS §19.

## W1 evaluation progress
Synthetic fixtures: 0 of the 30 required for the acceptance gate.

## Update rules
Updated in the last commit of a task PR when no other implementation PR is open; otherwise by the owner after merge. Verify against GitHub (PR state, CI) before changing a status. Do not overstate maturity.
