# Project status

**Last updated:** 18 December 2026 (documentation reconciliation: product direction, T-006 design record, task ledger; documentation only; verified against `main` 7098dac with no other open PR)
**Stage:** Phase 1 (foundation). Merged: docs, skeleton and CI, RESUME.md and the safe-landing protocol, decimal money module (T-002), job state machine (T-003), audit log (T-004), policy gate (T-005). T-006 (job store) is NOT started: a proposed design record exists in docs/design/T-006-job-store-design.md. T-004 and T-005 were each REJECTED by the first independent review; their remediation is on `main` (T-004: PR #13; T-005: PRs #14, #15, #16) and ChatGPT's later source reviews are recorded below. No workflow features exist. Proposed (not owner-accepted): an external agent access track, MCP preferred (D-039 to D-041, MS §20, T-033 to T-037). T-032 (durable policy persistence) is a separate proposed task.
**Branch / commit:** `main` at merge commit 7098dac (PR #17 merged). The only open pull request is the documentation PR for branch `docs/external-agents-and-t006-design` (review pending; not merged). Review records (reported by the owner on 16 Dec 2026; ChatGPT's review texts are not in the repository; these were static source reviews, and no independent test execution by ChatGPT is claimed): T-002: no blocking defect found; T-004: CONDITIONAL PASS, with the external audit-head operational warning and Windows validation outstanding; T-005: PASS with documented limitations (including in-memory approval and authorisation tracking across restarts and multiple gates). A pass is a source-review outcome, not production validation: no task is PRODUCTION-VALIDATED and nothing is WINDOWS-VALIDATED. Earlier history: T-004 REJECT (14 Dec), remediation PR #13; T-005 REJECT (14 Dec), PR #14, REJECT again (15 Dec: authorisation reuse, http remote endpoints), PR #15, follow-up findings (URL credentials, race-test strength), PR #16.
**Next task:** Owner decisions needed before any new coding: (1) review and merge (or reject) the documentation PR on `docs/external-agents-and-t006-design`; merging does not accept D-039 to D-043, which stay PROPOSED or OPEN until the owner says so; (2) decide O-13 (T-006 single-worker lease design versus a simpler OS file lock) and O-15 (one or two T-006 PRs), then set T-006 `READY`; T-006 has NOT been started or claimed; (3) confirm that the owner-reported T-004 and T-005 reviews (CONDITIONAL PASS and PASS with documented limitations; the repository holds no review texts) are accepted, since the ledger now shows both `MERGED`; (4) confirm the new task IDs (T-032 durable policy persistence; T-033 to T-037 external agent access) and, later, O-14 (MCP transport, authentication, what may be returned to an agent) in T-033; (5) operational: off-machine audit-head export (D-032 proposed, T-031) and Windows validation (T-020); start-up must call `launch_check`; T-000 leftovers (licence D-017, repository protections); accept or reject the still-proposed decisions D-023 to D-032, D-034 and D-036. The PDFs in `docs/pdf/` do not reflect the 14 Dec specification edits or this reconciliation and were not regenerated. Session start and safe-landing procedure: docs/RESUME.md.

## Maturity (labels: PLANNED, IMPLEMENTED, TESTED, WINDOWS-VALIDATED, PRODUCTION-VALIDATED)

| Area | Maturity | Evidence |
|---|---|---|
| Documentation set (spec v3.1, task guide v2.0, AGENTS.md, decisions, backlog, RESUME.md) | Merged (PRs #1, #3) | Owner merged |
| Package skeleton, ruff, mypy, pytest, import-boundary test, secret-scan script, CI (T-001) | TESTED | PR #2 merged; CI green on `main`: quality jobs on Python 3.11 and 3.13 plus `core-without-optional-deps` |
| Decimal money module `core/money.py` (T-002) | TESTED; independent source review (ChatGPT, owner-reported 16 Dec 2026): **no blocking defect found** (not an independent test run; not PRODUCTION-VALIDATED) | 211 tests, merged (PRs #4 to #6, CI green on 3.11 and 3.13); the review text is not in the repository |
| Job state machine `core/state_machine.py` (T-003) | TESTED (R2) | Merged in PR #7; CI green on `main`; 62 state machine tests; transition table and retry policy are proposals (proposed D-028, D-029 in the T-003 handoff) |
| Audit log `core/audit.py` (T-004) | TESTED (R3); independent source review (ChatGPT, owner-reported): **CONDITIONAL PASS**; outstanding: the external audit-head export is an operational requirement (truncation and rewrite are undetectable without it) and Windows validation (T-020); not PRODUCTION-VALIDATED | 146 audit tests; every append verifies the whole chain; verification is read-only; head export to a file and a launch check exist (the application start-up task must call `launch_check`); a compromised chain is never appended to, so it cannot record its own failure (accepted as D-038); Windows locking not validated; proposed D-030 to D-032 in the T-004 handoff |
| Policy gate `core/policy.py` and redaction `core/redaction.py` (T-005) | TESTED (R3); independent source review (ChatGPT, owner-reported): **PASS with documented limitations**: approval and authorisation use is tracked in memory only, so it is forgotten on restart and not shared between gates (durable tracking needs an owner decision, D-035, with the SQLite job store), plus the heuristic-redaction and in-process-forgery limits; not PRODUCTION-VALIDATED | 782 passed (whole suite on `main`, verified 16 Dec 2026); also: authorisations are single-use, remote endpoints must be https without credentials or fragments, the restart and multi-gate reuse limitation is documented (D-035 durable tracking needs an owner decision); earlier text: 719 passed, 1 skipped locally; gate derives locality from a provider registry and the payload hash from a sealed redaction result, issues audited `Authorisation` capabilities, requires a recorded approval for the exact preview (content and destination), audits transfer begin and end, and denies any local-to-cloud fallback; approvals expire (15 minutes default, 24 hours maximum) and are single-use (D-035 accepted); INTERNAL remote needs approval (D-033 accepted); listed-term names (D-037 accepted); redaction labels each finding deterministic, heuristic or listed-term; names are found only if the firm lists them; proposed D-034 and D-036 in the T-005 handoff |
| 90% safe-landing protocol (AGENTS.md, docs/RESUME.md, handoff template, docs consistency test) | Merged (PR #8) | Process and documentation only; usage monitoring is best effort because the agent usually cannot see a usage meter |
| T-006 design record (docs/design/T-006-job-store-design.md) | PROPOSED design only; no code, no maturity | D-042 proposed, D-043 open (O-13); documentation PR pending owner review |
| External agent access, MCP first (MS §20, T-033 to T-037) | PLANNED; proposed only | D-039 to D-041 proposed; nothing implemented or tested |
| Everything else in docs/TASKS.md | PLANNED | No code |
| Anything on the Windows machines | Nothing WINDOWS-VALIDATED | T-020 |

## Completed and tested features
Quality tooling and CI (T-001), the decimal money module (T-002), the job state machine (T-003), the audit log (T-004) and the policy gate (T-005). No user-facing workflow exists. Test count on `main`: 782 passed, 1 skipped (verified locally 16 Dec 2026).

## Repository state, verified 12 Dec 2026 (read-only API queries; not re-verified on 13 Dec)
- `.gitignore`: hardened block present (verified with `git check-ignore`: workspace/, data/, *.sqlite3, .env.* except .env.example, model weights, secrets/, *.pem ignored; synthetic fixture PDFs/XLSX not ignored).
- Repository is public. GitHub secret scanning: **enabled**. Push protection: **enabled**. Dependabot security updates: disabled. Secret-scanning non-provider patterns and validity checks: disabled.
- Branch protection on `main`: **none** (API returns "Branch not protected"). Rulesets: **none**. Required pull requests are therefore not enforced by GitHub. Owner decision (O-10).
- GitHub Actions settings (default workflow permissions, fork-PR approval): not readable from the agent's session; owner to check.
- Licence: `LICENSE` is still The Unlicense (D-017 OPEN, owner decision).

## Known bugs / risks
- Licence not yet a deliberate decision (D-017, O-01).
- Complexity of the proposed T-006 design for phone-based review (R-05); the owner can simplify or split it (O-13, O-15).
- External agent access would add data-flow boundaries; returning tool results to an agent may itself be a transfer to a hosted model (R-06, D-040). Nothing exposed yet.
- No branch protection or ruleset on `main` (O-10).
- Dev dependencies are pinned by exact version but not hash-locked (needs network to generate hashes; separate task).
- GitHub Actions are pinned to version tags (`@v4`, `@v5`), not commit SHAs. The agent session cannot resolve SHAs for third-party repositories; owner or a task with network access should pin them.
- The secret scanner (`scripts/secret_scan.py`) is regex-based and scans current tracked files only. A one-off scan of all 10 commits on 12 Dec 2026 found one hit: a dummy string in the test file at commit d2756c8 (a false positive, renamed in the next commit). Any future history-scanning CI step must allow-list that commit. GitHub secret scanning (enabled) covers server-side history.
- No Windows validation yet (T-020). Minimum Python 3.11 is an unvalidated choice for the Windows machines.
- Upstream interfaces for LiteParse/OCRia and BitNet.cpp are documented but unverified by running software (MS Appendix E).
- Proposed decisions D-023 to D-029 (min Python 3.11; in-repo secret scan; money bounds; zero canonicalisation; Dr/Cr and blank handling; state machine table; retry policy) are listed in docs/agent_handoff/T-003.md and are NOT yet in docs/DECISIONS.md. Owner to add or reject. The hash-locked lockfile follow-up is still a separate task.

## Open questions
O-01 to O-15 in MS §19 (O-13 T-006 exclusion design, O-14 external-agent transport and returned data, O-15 T-006 PR split).

## W1 evaluation progress
Synthetic fixtures: 0 of the 30 required for the acceptance gate.

## Update rules
Updated in the last commit of a task PR when no other implementation PR is open; otherwise by the owner after merge. A PARTIAL task's handoff file is the source of truth until the task is finished (docs/RESUME.md). Verify against GitHub (PR state, CI) before changing a status. Do not overstate maturity.
