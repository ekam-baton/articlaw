# Project status

**Last updated:** 13 December 2026 (T-005 merged; approval expiry in review)
**Stage:** Phase 1 (foundation). Merged: docs, skeleton and CI, RESUME.md and the safe-landing protocol, decimal money module (T-002), job state machine (T-003), audit log (T-004), policy gate (T-005, merged without expiry; expiry follows in the open PR). No workflow features exist.
**Branch / commit:** `main` at merge commit 9c42b0e (PR #11, T-005 as first pushed: it does NOT yet include approval expiry). Open: the expiry follow-up PR from `task/T-005-approval-expiry` (R3 code, awaiting independent review).
**Next task:** Owner: merge the approval-expiry follow-up PR (until then `main` has approvals that never expire) and arrange an independent second-AI review of `core/policy.py` and `core/redaction.py`; independent reviews of `core/money.py` (ChatGPT) and `core/audit.py` (none recorded yet); T-000 leftovers (licence D-017, repository protections); accept or reject proposed decisions D-023 to D-033 (T-003, T-004, T-005 handoffs). After T-005 merges: T-006 (job store, R2). T-007 and T-027 are unblocked now. Session start and safe-landing procedure: docs/RESUME.md.

## Maturity (labels: PLANNED, IMPLEMENTED, TESTED, WINDOWS-VALIDATED, PRODUCTION-VALIDATED)

| Area | Maturity | Evidence |
|---|---|---|
| Documentation set (spec v3.1, task guide v2.0, AGENTS.md, decisions, backlog, RESUME.md) | Merged (PRs #1, #3) | Owner merged |
| Package skeleton, ruff, mypy, pytest, import-boundary test, secret-scan script, CI (T-001) | TESTED | PR #2 merged; CI green on `main`: quality jobs on Python 3.11 and 3.13 plus `core-without-optional-deps` |
| Decimal money module `core/money.py` (T-002) | TESTED, **not independently reviewed** | 211 tests, merged (PRs #4 to #6, CI green on 3.11 and 3.13). R3 second-AI review (ChatGPT) pending; do not treat as approved |
| Job state machine `core/state_machine.py` (T-003) | TESTED (R2) | Merged in PR #7; CI green on `main`; 62 state machine tests; transition table and retry policy are proposals (proposed D-028, D-029 in the T-003 handoff) |
| Audit log `core/audit.py` (T-004) | TESTED (R3), **not independently reviewed**; merged (PR #10) | 113 audit tests plus 17 mutation checks; 391 passed, 1 skipped locally; truncation and rewrite detection need an off-machine head export; Windows locking not validated; proposed D-030 to D-032 in the T-004 handoff |
| Policy gate `core/policy.py` and redaction `core/redaction.py` (T-005) | TESTED (R3), **not independently reviewed**; PR #11 merged, expiry in the follow-up PR | 158 policy and 60 redaction tests plus 37 mutation checks; 609 passed, 1 skipped locally; redaction is heuristic and does not detect names or free text; approvals expire (default 15 minutes, owner decision) but are not single-use; proposed D-033 to D-036 in the T-005 handoff |
| 90% safe-landing protocol (AGENTS.md, docs/RESUME.md, handoff template, docs consistency test) | Merged (PR #8) | Process and documentation only; usage monitoring is best effort because the agent usually cannot see a usage meter |
| Everything else in docs/TASKS.md | PLANNED | No code |
| Anything on the Windows machines | Nothing WINDOWS-VALIDATED | T-020 |

## Completed and tested features
Quality tooling and CI (T-001), the decimal money module (T-002), the job state machine (T-003) and the audit log (T-004). No user-facing workflow exists. Test count on `main`: 277 passed, 1 skipped (verified locally 13 Dec 2026); the T-005 branch has 609 passed, 1 skipped.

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
