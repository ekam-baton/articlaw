# Handoff: T-0xx — <task title>

Copy this file to `docs/agent_handoff/T-0xx.md` (or update the existing one; never start a second file for the same task). About one page; a PARTIAL report may run longer. No client data, no secrets. Procedure: docs/RESUME.md ("Safe landing"). Never state an exact usage percentage you could not observe, and never say work is saved unless you verified it on GitHub.

- **Task ID and title:**
- **Task description:** (one or two lines from docs/TASKS.md)
- **Agent:** (Claude / Gemini / other) **Date:**
- **Outcome:** COMPLETE | PARTIAL. PARTIAL unless every acceptance criterion is genuinely met with evidence.
- **Safe-landing trigger:** none | ~90% usage / first usage warning | usage limit reached | owner asked | other (describe; no invented percentages)
- **Branch:** (current GitHub branch)
- **Base commit:** (SHA the branch started from)
- **Latest pushed commit SHA:** (verified with `git ls-remote origin <branch>` or GitHub, not from memory)
- **Saved to GitHub:** YES, everything | NO. If not everything, list exactly which changes have not reached GitHub and where they are (sandbox, patch file, chat text).
- **PR:** (number and link; draft or ready; the agent never merges)
- **Files changed:** (list; note any file outside the task's allowed list and why)
- **Work completed:**
- **Work pending:** (what remains of the acceptance criteria)
- **Tests run:** (exact commands)
- **Test results:** (pass/fail counts; failures verbatim; anything skipped and why)
- **Known errors and unresolved issues:** (failing tests, broken or unverified code, open questions)
- **Exact next steps for the next Claude account:** (numbered, in order; name the first file to open and the first command to run; say what must not be redone)
- **Decisions and assumptions:**
- **Security checks:** (secrets scan, no content in logs, no float money, no network in tests, gates not bypassed, etc.)
- **Acceptance criteria:** (each criterion from the task: met / not met / evidence)
- **Known limitations:**
- **Proposed decisions for docs/DECISIONS.md:** (do not edit that file unless told to)
- **Maturity claims:** (feature, label, evidence; never above what the tests show)
- **Recommended next task:**
