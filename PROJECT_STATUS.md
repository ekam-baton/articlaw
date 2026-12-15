# Project status

**Last updated:** 15 December 2026 (owner accepted D-033, D-035, D-037, D-038; T-005 remediation in a new PR)
**Stage:** Phase 1 (foundation). Merged: docs, skeleton and CI, RESUME.md and the safe-landing protocol, decimal money module (T-002), job state machine (T-003), audit log (T-004), policy gate (T-005). The independent review REJECTED both T-004 and T-005 as merged; the T-004 fix is merged (PR #13) and the T-005 fix is in a new PR from `task/T-005-policy-gate-v2`. No workflow features exist.
**Branch / commit:** `main` at merge commit d8dbb85 (PR #13, T-004 remediation). `main` still has the REJECTED T-005 code (the policy gate trusts a caller-supplied locality and payload hash and has no approval expiry): PR #12 was merged into the T-004 branch, not `main`. Open (R3, awaiting independent re-review): PR #13 `task/T-004-full-chain-verify` (audit fix) and PR #12 `task/T-005-approval-expiry` (policy remediation; also contains PR #13's commits).
**Next task:** Owner: arrange the independent re-review of the T-004 fix (merged) and of the T-005 PR, then merge the T-005 PR; independent review of `core/money.py` (ChatGPT); T-000 leftovers (licence D-017, repository protections); accept or reject the still-proposed decisions D-023 to D-032, D-034 and D-036. T-006 (job store) must not start until T-004 and T-005 pass independent review. The PDFs in `docs/pdf/` do not yet reflect the 14 Dec specification edits. Session start and safe-landing procedure: docs/RESUME.md.

## Maturity (labels: PLANNED, IMPLEMENTED, TESTED, WINDOWS-VALIDATED, PRODUCTION-VALIDATED)

| Area | Maturity | Evidence |
|---|---|---|
| Documentation set (spec v3.1, task guide v2.0, AGENTS.md, decisions, backlog, RESUME.md) | Merged (PRs #1, #3) | Owner merged |
| Package skeleton, ruff, mypy, pytest, import-boundary test, secret-scan script, CI (T-001) | TESTED | PR #2 merged; CI green on `main`: quality jobs on Python 3.11 and 3.13 plus `core-without-optional-deps` |
| Decimal money module `core/money.py` (T-002) | TESTED, **not independently reviewed** | 211 tests, merged (PRs #4 to #6, CI green on 3.11 and 3.13). R3 second-AI review (ChatGPT) pending; do not treat as approved |
| Job state machine `core/state_machine.py` (T-003) | TESTED (R2) | Merged in PR #7; CI green on `main`; 62 state machine tests; transition table and retry policy are proposals (proposed D-028, D-029 in the T-003 handoff) |
| Audit log `core/audit.py` (T-004) | TESTED (R3); the independent review REJECTED the merged code; remediation merged in PR #13, **not independently re-reviewed** | 146 audit tests; every append verifies the whole chain; verification is read-only; head export to a file and a launch check exist (the application start-up task must call `launch_check`); a compromised chain is never appended to, so it cannot record its own failure (accepted as D-038); truncation and rewrite detection need an off-machine head export; Windows locking not validated; proposed D-030 to D-032 in the T-004 handoff |
| Policy gate `core/policy.py` and redaction `core/redaction.py` (T-005) | TESTED (R3), independent review: REJECT on the merged code; remediation in the new PR from `task/T-005-policy-gate-v2`, **not independently re-reviewed** | 719 passed, 1 skipped locally; gate derives locality from a provider registry and the payload hash from a sealed redaction result, issues audited `Authorisation` capabilities, requires a recorded approval for the exact preview (content and destination), audits transfer begin and end, and denies any local-to-cloud fallback; approvals expire (15 minutes default, 24 hours maximum) and are single-use (D-035 accepted); INTERNAL remote needs approval (D-033 accepted); listed-term names (D-037 accepted); redaction labels each finding deterministic, heuristic or listed-term; names are found only if the firm lists them; proposed D-034 and D-036 in the T-005 handoff |
| 90% safe-landing protocol (AGENTS.md, docs/RESUME.md, handoff template, docs consistency test) | Merged (PR #8) | Process and documentation only; usage monitoring is best effort because the agent usually cannot see a usage meter |
| Everything else in docs/TASKS.md | PLANNED | No code |
| Anything on the Windows machines | Nothing WINDOWS-VALIDATED | T-020 |

## Completed and tested features
Quality tooling and CI (T-001), the decimal money module (T-002), the job state machine (T-003) and the audit log (T-004). No user-facing workflow exists. Test count on `main`: 277 passed, 1 skipped (verified locally 13 Dec 2026); the PR #12 branch has 674 passed, 1 skipped.

## Repository state, verified 12 Dec 2026 (read-only API queries; not re-verified on 13 Dec)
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
- Proposed decisions D-023 to D-029 (min Python 3.11; in-repo secret scan; money bounds; zero canonicalisation; Dr/Cr and blank handling; state machine table; retry policy) are listed in docs/agent_handoff/T-003.md and are NOT yet in docs/DECISIONS.md. Owner to add or reject. The hash-locked lockfile follow-up is still a separate task.

## Open questions
O-01 to O-12 in MS §19.

## W1 evaluation progress
Synthetic fixtures: 0 of the 30 required for the acceptance gate.

## Update rules
Updated in the last commit of a task PR when no other implementation PR is open; otherwise by the owner after merge. A PARTIAL task's handoff file is the source of truth until the task is finished (docs/RESUME.md). Verify against GitHub (PR state, CI) before changing a status. Do not overstate maturity.
