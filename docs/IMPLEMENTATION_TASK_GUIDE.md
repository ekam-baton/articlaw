# ARTICLAW — Implementation Task Guide

**Version 2.1 (draft) | 18 December 2026 | Smartphone-first | Free tools | Synthetic data only**

*v2.1 additions are proposals until the owner accepts the related decisions, except where marked owner-approved. On 19 Dec 2026 the owner approved O-13 (D-043: file lock for the T-006 worker), O-15 (D-045: T-006 delivered as T-006A then T-006B) and O-14 (D-044: conservative local-first MCP). Proposed and not yet accepted: D-039 to D-042. Task IDs T-000 to T-037 are unchanged (both T-006 sub-tasks are R3 and the T-008, T-014, T-032 and T-033 dependencies were reviewed 19 Dec 2026); T-006A and T-006B are sub-tasks of T-006.*

This guide turns Master Specification v3.2 draft (docs/MASTER_SPECIFICATION.md, cited as "MS §n") into small, sequential tasks. It replaces Task Guide v1.0. Task status lives in docs/TASKS.md; this guide holds the full scope, acceptance criteria, tests and security requirements.

## 1. Working method

- The repository already exists (public, `ekam-baton/articlaw`). Nothing in this guide is implemented yet; every task below is PLANNED until its handoff record and PROJECT_STATUS.md say otherwise.
- Use synthetic data only. Never paste client documents, client details, secrets, bot tokens, API keys or local configuration into GitHub or any AI chat.
- Work in order. A task starts only when its dependencies are MERGED. Do not skip acceptance criteria.
- One agent implements one task on one branch (`task/T-0xx-short-name`). The owner merges. The roles, risk tiers, review protocol and token-saving rules are in MS §15 and AGENTS.md; they are not repeated here.
- **External agent access (MCP and platform consumers) is a separate, parallel track** (section 13B, T-033 to T-037). It is proposed, not implemented, and no task in it is a dependency of any W1 task (T-007 to T-020).
- **OCRia (T-011) and BitNet.cpp (T-018) are optional.** Skipping either must not block any other task, and the base application, its tests and digital-PDF processing must work without them.

## 2. Standard task template

Each task below has: Objective, Scope, Dependencies, Acceptance criteria, Tests, Security requirements. Every task additionally ends with a handoff record (docs/agent_handoff/TEMPLATE.md).

## 3. Definition of done for every task

Small, reviewable diff. Tests pass in CI. No secrets or client data. Docs and handoff updated. Errors are explicit. Review and export gates cannot be bypassed. Limitations stated. Feature maturity is never overstated: mark a feature PLANNED, IMPLEMENTED, TESTED, WINDOWS-VALIDATED or PRODUCTION-VALIDATED (MS §0) and only as the evidence supports.

## 4. Dependency overview

| Task | Title | Depends on | Optional | Risk |
|---|---|---|---|---|
| T-000 | Repository audit, baseline docs and safety hardening | none | no | R1 |
| T-001 | Project skeleton, quality tooling and CI | T-000 | no | R2 |
| T-002 | Decimal money module | T-001 | no | R3 |
| T-003 | Job state machine | T-001 | no | R2 |
| T-004 | Audit log with hash chain | T-001 | no | R3 |
| T-005 | Sensitivity classes and policy gate | T-004 | no | R3 |
| T-006 | SQLite job store, migrations and dummy job (umbrella for T-006A and T-006B) | T-006A, T-006B | no | R3 |
| T-006A | Job store, audit-first writer and synchronous dummy pipeline | T-003, T-004, T-005 | no | R3 |
| T-006B | Worker, single-worker file lock, maintenance mode and bounded shutdown | T-006A | no | R3 |
| T-007 | Synthetic bank statement fixture generator | T-002 | no | R2 |
| T-008 | Document ingestion and workspace safety | T-004, T-006A | no | R3 |
| T-009 | Native PDF text extraction and page routing | T-008, T-007 | no | R2 |
| T-010 | OCR abstraction layer | T-009 | no | R2 |
| T-011 | OCRia-nano-1.5 / LiteParse adapter (OPTIONAL) | T-010 | yes | R2 |
| T-012 | Bank statement deterministic parser | T-007, T-009, T-010, T-002 | no | R2 |
| T-013 | Bank statement verification | T-012 | no | R3 |
| T-014 | Review interface and Excel export | T-013, T-006A, T-006B, T-004 | no | R3 |
| T-015 | Golden tests and fault injection harness | T-014, T-007 | no | R2 |
| T-016 | Telegram intake (optional interface) | T-014, T-008 | no | R3 |
| T-017 | Provider-independent LLM gateway | T-005, T-004 | no | R3 |
| T-018 | BitNet.cpp provider (OPTIONAL) | T-017 | yes | R3 |
| T-019 | Model-assisted structure identification for unknown layouts | T-017, T-012, T-013 | no | R3 |
| T-020 | Windows validation, backup/restore and W1 shadow-mode readiness | T-014, T-015 | no | R2 |
| T-021 | Invoice workflow (W5) | T-020, T-017 | no | R3 |
| T-022 | GST workflow (W6) | T-021 | no | R3 |
| T-023 | Net worth certificate (W3) | T-022 | no | R3 |
| T-024 | Annual reports (W2) | T-023 | no | R3 |
| T-025 | Project report and CMA data (W4) | T-024 | no | R3 |
| T-026 | Trademark screening (W7) | T-025 | no | R2 |
| T-027 | Multi-currency amount formatter (U3) | T-002 | no | R3 |
| T-028 | Live currency converter (U2) | T-027 | no | R2 |
| T-029 | PDF compressor (U1) | T-001 | no | R2 |
| T-030 | Compliance due-date calendar | T-025 | no | R2 |
| T-031 | Operational hardening and licence audit | T-020 | no | R2 |
| T-032 | Durable policy persistence (follow-up to T-005 and T-006A) | T-005, T-006A | no | R3 |
| T-033 | Stable external tool contract (design) | T-005, T-006A | no | R3 |
| T-034 | MCP server | T-033, T-014 | no | R3 |
| T-035 | Google ADK consumer validation | T-034 | no | R2 |
| T-036 | Microsoft Agent Framework consumer validation | T-034 | no | R2 |
| T-037 | Claude and other compatible client validation | T-034 | yes | R2 |

Parallel work is allowed only when two tasks' file sets are disjoint and the owner records both claims. Example: T-016 (`bot/`) and T-017 (`core/llm/`). Sequential is the default because free usage limits and one reviewer make parallel work rarely worth it.

## 5. Phase 0 - Safe start

### T-000 — Repository audit, baseline docs and safety hardening
**Risk tier:** R1 | **Depends on:** none | **Spec:** MS §0, §15.7, §19 (O-01, O-10)

**Objective.** Turn the existing public repository (LICENSE, .gitignore, README stub, one commit) into a verified safe baseline and land this documentation set.

**Scope.**
- Review and merge the documentation PR (README, AGENTS.md, CLAUDE.md, GEMINI.md, PROJECT_STATUS.md, CHANGELOG.md, docs/*).
- Append the hardening block to `.gitignore` (workspace/, data/, private/, runtimes/, *.sqlite, *.sqlite3, *.db, .env.* except .env.example, *.gguf, *.onnx, *.safetensors, model caches). Keep the existing template lines. Do NOT add a blanket `*.pdf` or `*.xlsx` ignore: synthetic fixtures must be committable.
- Note template traps: `lib/` is ignored (do not name a source folder `lib`); `*.manifest` and `*.spec` are ignored (name manifests `*.manifest.json`).
- Owner decides the licence deliberately (O-01): keep The Unlicense knowingly, or replace it. Record the outcome as D-017 in docs/DECISIONS.md.
- Owner checks repository settings (O-10): pull requests required, branch protection or ruleset on `main`, secret scanning and push protection enabled. Record what was and was not available.
- Confirm the single existing commit contains no secrets or client data.

**Acceptance criteria.**
- The documentation PR is merged by the owner after reviewing the full diff.
- `.gitignore` ignores every item listed above while still allowing synthetic PDF/XLSX fixtures.
- D-017 (licence) is marked ACCEPTED with the owner's choice, or explicitly deferred with a reason.
- PROJECT_STATUS.md records which repository protections are on, off or unavailable.
- `git ls-files` shows only intended files.

**Tests.**
- Manual checklist (no code). Verify ignore rules with `git check-ignore -v` on sample paths such as `workspace/a`, `x.sqlite3`, `.env.local`, `m.gguf`, and confirm `.env.example` and `tests/fixtures/a.pdf` are NOT ignored.

**Security requirements.**
- No secrets, tokens or client data anywhere in the PR.
- No agent merges; the owner merges.

### T-001 — Project skeleton, quality tooling and CI
**Risk tier:** R2 | **Depends on:** T-000 | **Spec:** MS §4.2, §4.3, §13, §14

**Objective.** Create the smallest installable Python package, quality tooling and CI so every later task has a safety net.

**Scope.**
- `pyproject.toml` with the `articlaw` package (flat layout per MS §4.2), pinned dev dependencies, and a documented lockfile approach. Choose the minimum Python version deliberately (3.11 or newer unless the Windows machines require otherwise) and record it.
- ruff (lint and format), mypy on `core/`, pytest. Empty `tests/unit`, `tests/integration`, `tests/golden`.
- GitHub Actions workflow: lint, type check, tests, secret scanning. Least-privilege `permissions`. A second job named `core-without-optional-deps` that installs only the base package and runs the suite.
- An import-boundary test enforcing MS §4.3 (core never imports tools/UI/bot; no module outside `core/ocr/adapters` or `core/llm/providers` imports an adapter).
- `.env.example` with placeholder names only. Optional pre-commit config.
- No bank-statement code, no AI/cloud calls, no unused frameworks.

**Acceptance criteria.**
- A clean checkout installs dev dependencies and runs the smoke test locally and in CI.
- CI fails if lint, types, tests or the secret scan fail.
- The import-boundary test passes and fails on a deliberately bad import (tested once, then reverted).
- No dependency beyond the minimum; each is justified in the handoff and listed in docs/MODELS.md.

**Tests.**
- Smoke test; import-boundary test; CI green on a fresh clone.

**Security requirements.**
- CI permissions are read-only unless a step needs more.
- Third-party actions pinned at least to a version tag; record the choice.
- No network calls in tests.

## 6. Phase 1 - Foundation

### T-002 — Decimal money module
**Risk tier:** R3 | **Depends on:** T-001 | **Spec:** MS §11

**Objective.** Provide the only sanctioned way to parse, compute, round, serialise and format money.

**Scope.**
- `core/money.py`: parse amounts from strings (commas including Indian grouping, currency symbols, parentheses as negatives, blanks, invalid values) into `Decimal`; reject `float` input with a clear error.
- Named rounding policies (default stated explicitly); helpers for add/subtract/sum that never touch float.
- Serialisation to and from JSON strings with no precision loss.
- Indian lakh/crore digit-grouping formatter (amount-to-words belongs to T-027).

**Acceptance criteria.**
- Positive, negative, zero, blank, invalid, parenthesised and symbol-prefixed inputs behave as documented.
- Any float argument raises; a static test finds no `float(` or float literal arithmetic in the module.
- Round-trip through JSON string is exact for generated values.
- Rounding policy is explicit in every function that rounds.

**Tests.**
- Unit tests for each input class and rounding mode; property-based tests (Hypothesis, optional dependency) for round trip and associativity of sums.

**Security requirements.**
- Error messages must not echo long input text.

### T-003 — Job state machine
**Risk tier:** R2 | **Depends on:** T-001 | **Spec:** MS §4.4

**Objective.** Encode job states and legal transitions so illegal changes are impossible by construction.

**Scope.**
- `core/state_machine.py`: CREATED, INGESTED, EXTRACTED, VERIFIED, NEEDS_REVIEW, APPROVED, EXPORTED, FAILED, CANCELLED, SUPERSEDED with an explicit transition table.
- `transition(job_state, target, reason, idempotency_key)`; FAILED requires a reason; bounded retry counter; terminal states have no outgoing transitions.
- APPROVED is reachable only from NEEDS_REVIEW; EXPORTED only from APPROVED.

**Acceptance criteria.**
- Every legal transition passes; every other (from, to) pair is rejected, proven by an exhaustive matrix test.
- Retries are bounded and counted; repeated identical requests are idempotent only with the same key.
- Documented diagram or table in the module docstring matches the code (test compares).

**Tests.**
- Exhaustive matrix test; retry-limit test; interrupted-job path tests.

**Security requirements.**
- No shortcut path to APPROVED or EXPORTED; no override flag.

### T-004 — Audit log with hash chain
**Risk tier:** R3 | **Depends on:** T-001 | **Spec:** MS §4.5, §11

**Objective.** Provide an append-only, tamper-evident audit trail that every later task writes to.

**Scope.**
- Event schema: actor, UTC timestamp, job ID, action, previous hash, optional override reason, object hashes. Allowlisted fields only.
- Canonical serialisation (sorted keys, UTF-8), SHA-256 chain, `append()`, `verify_chain()`, head-hash export, verification at launch.
- Storage: append-only JSON Lines file under the workspace with fsync on append, independent of the job database (task brief may revise).

**Acceptance criteria.**
- Editing, deleting a middle entry, or reordering entries is detected by `verify_chain()`.
- Truncation of final entries is detected when compared with an externally stored head hash (documented limitation otherwise).
- Events reject fields outside the allowlist and field names such as password or token.
- The result of each verification is itself audited when the stored chain is intact. A chain that fails verification is never appended to; the failure is returned to the caller to surface (D-038).

**Tests.**
- Tamper tests (edit, delete, reorder, truncate); canonicalisation stability test with fixed vectors; allowlist rejection test.

**Security requirements.**
- No document content, passwords, personal identifiers or secrets in any event.
- Restrictive file permissions on creation where the OS allows.

### T-005 — Sensitivity classes and policy gate
**Risk tier:** R3 | **Depends on:** T-004 | **Spec:** MS §5, §6.4

**Objective.** Enforce, before any provider call, where a job's data may go.

**Scope.**
- `core/policy.py`: PUBLIC, INTERNAL, CLIENT_CONFIDENTIAL; `decide_route(sensitivity, provider_locality, approval)` returning an auditable decision. Unknown values fail closed.
- Approval object bound to (job, provider, SHA-256 of the exact redacted payload and of the preview shown), with approver and timestamp; void if the payload hash changes. Approvals expire (default 15 minutes, maximum 24 hours) and are single-use (D-035). INTERNAL data to a REMOTE provider needs the same approval (D-033).
- Loopback resolution helper so a provider labelled LOCAL whose endpoint is not loopback is refused (D-013).
- Redaction interface plus detectors for structured identifiers (PAN, Aadhaar, GSTIN, IFSC, email, phone). Names are detected only if the firm lists them (opt-in listed terms, D-037); unlisted names and free text are NOT detected and the preview must say so.
- Every decision writes an audit event (T-004).

**Acceptance criteria.**
- Unauthorised cloud routing of CLIENT_CONFIDENTIAL data is denied by default and under every tested combination.
- Approval for payload A cannot authorise payload B.
- An expired approval, or one already used, is denied (D-035).
- LOCAL label with a non-loopback host is refused at registration.
- Decisions are audited without content.

**Tests.**
- Decision-table tests over every (sensitivity, locality, approval) combination; detector tests on synthetic identifiers; approval-binding tests.

**Security requirements.**
- Fail closed.
- Heuristic redaction is documented as imperfect in code and UI text.

### T-006 — SQLite job store, migrations and dummy job (umbrella; delivered as T-006A then T-006B)
**Risk tier:** R3 (both sub-tasks) | **Depends on:** T-006A, T-006B (sub-task dependencies below) | **Spec:** MS §4.4, §11 | **Design record:** docs/design/T-006-job-store-design.md (D-043 and D-045 ACCEPTED 19 Dec 2026; D-042 PROPOSED)

**Objective.** Persist jobs and prove the foundation end to end with a dummy pipeline before any real parsing. Practical scope: a foundation for W1, not a distributed-systems project.

**Owner decisions (19 Dec 2026).** O-13: single-worker exclusion uses an exclusive operating-system file lock through an established cross-platform library; the database lease, heartbeat, expiry and fencing design is removed from the initial scope. O-15: the work is delivered as two sequential PRs, T-006A and T-006B, below.

**Relation to the ledger.** T-006 is the umbrella ID. T-006A and T-006B are its two sub-tasks, not new feature areas. A task that lists T-006 as a dependency means both sub-tasks `MERGED`. After the dependency review of 19 Dec 2026, T-008, T-032 and T-033 depend on T-006A only, and T-014 depends on both T-006A and T-006B (reasons in docs/design/T-006-job-store-design.md section 3.1). Neither sub-task is `READY` until the owner has reviewed its revised scope and acceptance criteria.

**Out of scope for both.** Durable policy persistence (T-032); backup, restore and external head-hash storage (T-020); review UI and any approval path (T-014); any MCP or agent interface (T-033 onwards); multi-machine or distributed workers. No production approval path exists.

### T-006A — SQLite job store, audit-first writer and synchronous dummy pipeline
**Risk tier:** R3 (audit consistency, persistence and recovery) | **Depends on:** T-003, T-004, T-005 | **Spec:** MS §4.4, §11 | **Status:** BACKLOG, not READY

**Objective.** The durable job store and a dummy pipeline run synchronously in one process, with every state change audit-first and crash-consistent. No worker process, no file lock, no threads.

**Scope.**
- Versioned SQL migrations (the initial job-store migration: jobs, job_transitions, checkpoints, pending_ops), idempotent from an empty database. The migration runner enforces unique, strictly increasing, immutable versions (duplicates and non-increasing versions rejected at load; applied versions recorded with a hash of their SQL; mismatch or missing version fails closed) as in design section 3.3.
- SQLite job store using T-003 for every transition, transition history, hashed idempotency keys, the reason-code allowlist, the actor labels.
- Audit-first two-phase writer with `pending_ops`, positive-evidence reconciliation, commit confirmation and anchor append and validation (design sections 5 and 6); a read-only `iter_entries()` in `core/audit.py`.
- Cancellation (cooperative, T-003 legality) and checkpoints keyed by transition pair.
- A synchronous dummy pipeline (`core/dummy_pipeline.py`) taking a job from CREATED to EXPORTED, with the test-only `simulated_human` helper supplying APPROVED.
- A documented empty slot for the maintenance check at step 2 of the writer order (T-006B fills it).

**Acceptance criteria.**
- A dummy job passes CREATED to EXPORTED through legal transitions; illegal attempts fail.
- Re-running an interrupted dummy pipeline resumes from the persisted state or fails with a clear reason; no stage is repeated after its transition committed.
- Migrations apply from an empty database and are idempotent; a test asserts registry uniqueness and ordering, and the runner refuses a changed or missing applied migration.
- The audit chain verifies after the run; every committed transition has its audit event and confirmation.
- Idempotent replays of the same request produce no duplicate transition or audit event; a conflicting request with the same key is refused.
- Crash-point tests for the two-phase writer (after the audit append, before commit) reconcile with positive evidence only; ambiguous cases fail closed with `DatabaseBehindAudit`; the restore simulation and the pinned residual pass.
- Cancellation and checkpoint rules match design sections 7 and 8, including no checkpoint on retry transitions.
- No raw idempotency key, free-text reason, document content or secret appears in the database, the audit file or logs (canary tests).
- No `worker`, lock, heartbeat, lease or thread code exists in this PR.

**Tests.** Integration tests on temporary databases; migration, crash-point, reconciliation, confirmation-race, restore-simulation, cancellation, checkpoint, key and reason tests; mutation checks (design section 12.1). No test depends on real elapsed time beyond short, bounded waits.

**Security requirements.** Database lives in the ignored workspace; parameterised SQL only; audit names follow `core/audit.py` rules; no production approval path.

### T-006B — Worker process, single-worker file lock, maintenance mode and bounded shutdown
**Risk tier:** R3 (worker lifecycle, resource ownership, crash recovery and bounded shutdown) | **Depends on:** T-006A (must be `MERGED` and independently reviewed, with the review outcome recorded and owner-confirmed) | **Spec:** MS §4.4, §11 | **Status:** BACKLOG, not READY

**Objective.** A single worker process that runs the dummy pipeline with exclusive access, can be stopped and recovered safely, and supports maintenance mode, using an operating-system file lock.

**Scope.**
- Worker process (`core/worker.py`) running the T-006A dummy pipeline with the fixed start-up order: file lock, maintenance check, strict head comparison, `launch_check()` in a short transaction, reconciliation, start anchor, polling (design section 9.3), and the head-export rules (9.4).
- Single-worker exclusion (`core/worker_lock.py`) with an established cross-platform Python file-locking library (no custom OS primitives): acquired before processing; non-blocking; a second worker fails with `WORKER_ALREADY_RUNNING` and a clear diagnostic; released on normal shutdown; released by the operating system when the process terminates; local filesystem only; one machine; SQLite keeps responsibility for transactions and integrity (design section 9.2). `filelock` is a **candidate only**; nothing is adopted until the library adoption gate in design section 9.2 is met (version and licence recorded in docs/MODELS.md; the selected backend verified to use a genuine OS-level lock on each supported platform; process-termination release tested; Windows validated under T-020).
- Maintenance mode (a maintenance-table migration whose version is allocated against the actual registry when T-006B is prepared, never fixed in advance; design section 3.3; the check at writer step 2, `enter_maintenance`, `exit_maintenance`, `status`), where entry needs the worker lock (design section 11).
- Bounded cleanup and shutdown (`core/bounded.py`, `run_bounded`) with the ordered shutdown steps and exit code 75 on an abandoned or refused step (design section 10).
- Worker lifecycle and crash-recovery tests.
- Documentation of Windows and Linux lock behaviour and the validation each needs.

**Removed from scope (owner decision O-13).** Lease table, lease TTL and expiry, fencing epoch, heartbeat thread and its quiescent pause, lease acquire/renew/release, `LeaseLost`/`LeaseHeld`, `HeartbeatStuck`, two-process lease-expiry tests.

**`run_bounded` and teardown rules (normative for implementation and tests).**
- The decision cell has the states PENDING, COMPLETED, FAILED and ABANDONED, guarded by a mutex. The first transition out of PENDING wins; later attempts are no-ops.
- A waiter wake-up is only a hint. After any wake-up the main thread takes the mutex and reads the cell. If the cell is COMPLETED or FAILED it uses the result. If it is still PENDING it compares the injected monotonic clock with the deadline: before the deadline it waits again for the remaining time; only at or after the deadline may it transition PENDING to ABANDONED. An early or spurious wake-up never abandons.
- After recording COMPLETED or FAILED the helper never touches its guarded resource again. After ABANDONED (a helper that has started and whose deadline genuinely expired) the helper keeps ownership of the guarded resource permanently, the main thread never accesses it again, late helper results are discarded, and an abandoned step is never retried in-process. A refused registration (helper never started) is a different case, described in the helper registry bullet below.
- Test barriers and hooks sit before mutex acquisition, never inside the critical section, and carry their own timeouts so a test cannot deadlock.
- Production helper registry: registration (closed check, cap check, thread creation, entry and start) is one critical section under the registry lock; a failed or refused registration (Case A: registry closed, cap exceeded or thread start failure, raised as `RegistryClosed`, `TooManyHelpers` or `HelperStartFailed`) means the helper never started: `fn` is never invoked, the main thread keeps ownership of the resource, no thread or entry remains, and the state is not ABANDONED. Teardown closes the registry under the same lock before its final snapshot. A helper never removes its own entry. Entries are removed only by a reap that confirms the thread has terminated, so teardown can never miss a helper that has recorded its outcome but is still unwinding. Completed handles are reaped at the next `run_bounded` call, after a terminal state is observed, and at teardown, so they do not accumulate; the cap (`MAX_HELPERS`, 8) is checked after a reap. Diagnostics live in a bounded ring buffer (16 entries of step, final state, deadline, exception type name; no content) and a leak flag records helpers still alive at teardown.
- Bounded shutdown: the stop anchor and connection close follow the ownership rules in the design record (section 10) and are individually time-bounded; the worker lock is then released on the main thread; on an abandoned or refused step the process exits with code 75 (`os._exit`) rather than hanging, and the operating system releases the lock.

**Acceptance criteria.**
- The file-locking library meets the adoption gate in design section 9.2 before it is added: version and licence in docs/MODELS.md; the selected backend verified to use a genuine OS-level lock on each supported platform (no file-existence soft lock); process-termination release tested; Windows validated under T-020 (not claimed until then); `filelock` is a candidate only.
- The lock is acquired before any job processing; a second worker (a real second process) fails safely with `WORKER_ALREADY_RUNNING`, no audit event, no database row.
- The lock is released on normal shutdown; a worker killed with SIGKILL leaves no held lock and a new worker starts (validated on Linux; Windows is not claimed until T-020).
- Killing the worker mid-job leaves a job that resumes through reconciliation or fails with a clear reason.
- Start-up order, strict head check, `launch_check` in the transaction, start and stop anchors behave as in the design record; failures fail closed.
- Maintenance mode: entry refused while a worker holds the lock or while pending or unconfirmed rows exist; every write refused while active, including from another process; exit is the single exception.
- `run_bounded`: a spurious wake-up with an unexpired deadline does not abandon; only an expired deadline abandons; the first transition wins; no helper access after a terminal state is recorded; Case B: a hung step whose helper has started is abandoned after the genuine deadline, the helper keeps the resource, the main thread never touches it again, the late result is discarded, and the step is never retried; Case A: a refused registration is never reported or tested as ABANDONED and leaves resource ownership with the main thread; teardown completes within its bound or exits with the bounded exit; completed helper handles are reaped and the registry does not grow across many runs; teardown still finds a helper that recorded a terminal state but has not yet terminated; teardown first closes the registry atomically under the registry lock (closing flag, reap and final snapshot in one critical section), so no helper can register or start after closure or between closure and the snapshot, a registration after closure is refused (Case A) without starting a thread or leaving a handle, and all registered helpers are joined within the one overall teardown deadline; diagnostics and the leak flag are populated.
- No cross-machine, network-filesystem or distributed-worker support is claimed; the limits are stated in the docs.
- All T-006A tests still pass; no lease or heartbeat code exists.

**Tests.** Worker lock tests with real subprocesses (second worker, normal release, SIGKILL release, non-inheritance); start-up and head-export cases; maintenance tests; lifecycle and crash-recovery tests; shutdown and exit tests with a subprocess termination proof; `run_bounded` race, registry and teardown tests (design section 12.2).
- Registry-closing tests: no registration after closure; no helper can start between closure and the final snapshot (barrier before lock acquisition, both orderings); registered helpers are joined within the overall deadline; a failed registration (start failure, cap, closed; Case A) leaves no orphan thread or registry entry, `fn` is not invoked and the main thread keeps the resource; separate Case B tests cover a started helper whose deadline expires (ABANDONED, helper keeps the resource, no main-thread access, late result discarded, no retry); neither case's tests replace the other's.
- `run_bounded` tests use a shared fake timeline (a simulated timeout advances the injected monotonic clock; a spurious wake-up does not), barriers before mutex acquisition, and a spy asserting no hook runs under the mutex. Subprocess termination is proved with a real child process.
- No test may depend on real elapsed time beyond short, bounded waits.

**Security requirements.** Lock and database live in the ignored workspace on a local disk; no lock-file content is used as evidence of a running worker; no document content, secrets or tokens in logs or exception text; the file-locking dependency is licence-checked and recorded.

## 7. Phase 2 - Workflow W1 (bank statement to Excel)

### T-007 — Synthetic bank statement fixture generator
**Risk tier:** R2 | **Depends on:** T-002 | **Spec:** MS §10, §14

**Objective.** Create the fixtures that all W1 tasks rely on, because no 'Synthetic Dataset 01' exists in the repository.

**Scope.**
- Seeded generator under `eval/` producing statement PDFs with a text layer in several fictional layouts, plus ground-truth JSON/XLSX.
- Variants: rasterised image-only 'scanned' PDF (optional skew/noise), and a password-protected PDF.
- Fictional bank names and obviously fake identifiers; every fixture visibly marked SYNTHETIC. No real bank logos or real-looking identifiers.
- Commit only small outputs; keep the generator reproducible.

**Acceptance criteria.**
- Same seed gives identical ground truth and identical row content.
- At least two layouts, each with digital and scanned variants, and one protected file.
- Ground-truth balances are internally consistent (checked with Decimal).
- A test fails if a fixture lacks the SYNTHETIC marker.

**Tests.**
- Determinism test; ground-truth consistency test; marker test.

**Security requirements.**
- Synthetic only. Reviewer confirms no identifier resembles a real account.

### T-008 — Document ingestion and workspace safety
**Risk tier:** R3 | **Depends on:** T-004, T-006A | **Spec:** MS §7.1, §5 | **Status:** BACKLOG (scope decided 26 Dec 2026; see "Before READY")

**Objective.** Accept a PDF into an existing job safely: validate it as hostile input, stage a content-addressed copy inside the job directory and record the input atomically and audit-first. Detail, rationale, threat analysis and the full acceptance and test lists are in the design record `docs/design/T-008-ingestion-design.md` (introduced by PR #26, which MUST be merged before this entry is merged, otherwise this reference is broken; owner decisions OD-1 to OD-17). Where this entry and the design record differ, stop and ask the owner; do not choose.

**Decided scope (owner dispositions of 26 Dec 2026, except OD-15 which stays open; the design record, section 11, is the detailed list).**
- `core/ingest/`: PDF only. Streaming SHA-256, byte checks, then a structural probe in a separate process. Limits: defaults 100 MiB and 300 pages with ceilings 250 MiB and 1000 pages; fixed caps of 200 000 objects, depth 32, 20 s and 512 MiB where the OS supports it (lowered by configuration, never raised). Enforced and best-effort limits are stated per row in the design record (Q2); only "enforced" rows are guarantees. The memory limit is Linux-only; Windows has timeout-only containment; there is NO sandbox, network isolation or filesystem isolation.
- Reject active content and anything not conclusively inspected (`InspectionIncomplete`); fail closed. Only the final revision is inspected.
- Encrypted PDFs: per-job password held only in memory; ONE attempt per call; no attempt limit is claimed; when the password is no longer available fail closed with `PasswordRequired`. AES-256 through `cryptography`.
- Workspace: the fixed layout `jobs/<job_id>/{input,scratch}` and `inbox/`, owner-only modes, a new guard module `core/ingest/paths.py`; `guard_db_path` and T-006A code untouched. Stage content-addressed copies inside the job directory before commit. No original filename is persisted anywhere. Sensitivity is fixed to `client_confidential`.
- Input recording: Option A. Migration `job_inputs` (the next free registry version, expected 2; confirmed free on `main` at `80a19f4` on 26 Dec 2026, re-check at claim) plus `JobStore.ingest_job` and `get_input`, atomic and audit-first. This edits R3-reviewed `core/job_store.py` and needs its own independent review. `advance_stage(Stage.INGEST)` stays available for the dummy pipeline; T-009 must call `get_input` and fail closed.
- Inbox: opaque `InboxId` interface (`inbox_save`, `inbox_open`, `inbox_discard`, read-only `inbox_list` and `inbox_report`); explicit discard only, no automatic deletion. Policy proposals accepted: 1 GiB and 20 files, ceilings 20 GiB and 1000 files, 7-day and 1-hour age labels, `REJECT_NEW`, best-effort (not strict) aggregate enforcement. Separate fixed scan bound 1 000 entries and report budget 1 GiB, with `truncated` and `unrecognised_entries`. Audit saves and actual discards with hashes only; listings and reports are read-only and unaudited. `InboxSaveUnrecorded` exposes the exact id in `recovery_id`, never in `str` or `repr`.
- Audit rejected inputs only for an existing job, with fixed reason hashes and no filename.
- Dependencies (candidates recorded in docs/MODELS.md; NOT adopted): `pypdf` and `cryptography` as core dependencies, with their transitive `cffi` and `pycparser`.
- Out of scope: retention and purge (a later task; orphan scratch files remain until then), a bulk cleanup helper (deferred), strict cross-process inbox limits (T-006B lock facility D-043 or a reservation scheme, separate scoping), T-006B itself, text extraction (T-009), OCR (T-010), any approval or export path.

**Acceptance criteria.** The criteria in section 9 of the design record (items 1 to 13) are this task's criteria, together with:
- Path traversal names, oversized files, zero-byte files, non-PDFs renamed .pdf and wrong passwords are rejected with explicit errors.
- A scan of the database, logs and audit file after a password job finds no password and no original filename.
- Hashes match known vectors.

**Tests.** Security tests for each rejection and each "enforced" row of the Q2 table; artefact scan for passwords and filenames; hash vectors; crash-injection at each step; inbox tests as listed in the design record. The AES-256 and pypdf tests run against the real installed libraries and are not skipped.

**Security requirements.**
- No content or filenames in logs. Never log or broadly expose an `InboxId` carried by `InboxSaveUnrecorded`.
- Treat PDFs as hostile input: limits enforced before and during parsing as the Q2 table states, and nothing is claimed beyond it.

**Dependency gate (before any dependency is added to `pyproject.toml`).** Rerun the design's version-specific evidence (Q2 and F17, observed at pypdf 6.17.0) at the chosen versions; reconcile the `eval` pin `pypdf==6.17.0` with the T-008 candidate (7.4.2); pin `cryptography`, `cffi` and `pycparser` explicitly; decide the hash-locking approach; record results in docs/MODELS.md; the independent reviewer checks them.

**Before READY.** All of: OD-1 to OD-14, OD-16 and OD-17 (including OD-5b and OD-17a to 17c) have explicit dispositions (done); OD-15 (claim, READY status and reviewer) is closed by the owner as part of the READY and CLAIMED action itself, so it is open until then; this guide entry and the docs/TASKS.md entry are updated in one reviewed PR, and the design record (PR #26) is merged first; the dependency records are in docs/MODELS.md (merged in PR #27); the migration version is confirmed free. A documentation update alone does not make T-008 READY. The owner sets READY and CLAIMED.

**Review.** R3: an independent reviewer who is not the implementing agent reviews the diff. Intended implementer: Claude. Independent R3 reviewer: Codex (ChatGPT), who accepted the role on 26 Dec 2026 (design review and implementation review). The claim itself (OD-15) is not yet made; the owner sets READY and CLAIMED.

### T-009 — Native PDF text extraction and page routing
**Risk tier:** R2 | **Depends on:** T-008, T-007 | **Spec:** MS §7.2, §7.3, §13

**Objective.** Extract text with coordinates from digital pages and decide which pages need OCR.

**Scope.**
- Choose the PDF library after a licence check (candidates in MS §13, O-07); record the decision in docs/MODELS.md and docs/DECISIONS.md.
- Extract words with page number and bounding box; document the coordinate system and units.
- Page classifier with configurable thresholds and recorded reasons; persist a `PageDecision` per page.
- No OCR in this task.

**Acceptance criteria.**
- Digital synthetic pages route NATIVE; image-only pages route OCR; a page with garbled glyph mapping routes OCR or UNUSABLE.
- Decisions are deterministic and boxes lie inside page bounds.
- Parsing runs under page-count and time limits.

**Tests.**
- Golden tests over T-007 fixtures; threshold boundary tests.

**Security requirements.**
- Library version pinned; parser treated as an attack surface (limits, worker process, no script execution).

### T-010 — OCR abstraction layer
**Risk tier:** R2 | **Depends on:** T-009 | **Spec:** MS §7.4 to §7.6

**Objective.** Define how OCR plugs in, so any engine is optional and swappable.

**Scope.**
- `core/ocr/`: `OcrEngine` protocol, `OcrPageResult` models, availability states, registry with lazy loading, `NullOcrEngine`, a `FakeOcrEngine` that returns ground truth for synthetic scans.
- Route OCR pages to the engine; map failures per MS §7.4; store provenance with origin OCR, engine ID and version.
- No real OCR dependency.

**Acceptance criteria.**
- With no engine installed, a job containing a scanned page ends FAILED (or NEEDS_REVIEW with a BLOCKER) with a clear reason and install hint; digital jobs are unaffected.
- With the fake engine, every OCR-derived value carries engine ID, version and a box.
- Importing `core` never imports an adapter (import-boundary test).
- No partial output is possible.

**Tests.**
- No-engine, fake-engine, timeout and malformed-result tests; import-boundary test.

**Security requirements.**
- OCR output is untrusted text; no execution or interpretation as instructions.

### T-011 — OCRia-nano-1.5 / LiteParse adapter (OPTIONAL)
**Risk tier:** R2 | **Depends on:** T-010 | **Spec:** MS §8, §19 (O-02, O-12)

**Objective.** Add OCRia-nano-1.5 through LiteParse as one optional OCR engine, after verifying the real upstream interface. Never a prerequisite for any other task.

**Scope.**
- Step 1, separate PR: write docs/integrations/ocria-liteparse.md (MS §8.8): pinned LiteParse and model versions, install commands, the API or CLI actually observed (names, signatures, JSON schema), licence text and reading, size on disk. Do not code against names in MS §8.2 until confirmed.
- Step 2: `core/ocr/adapters/liteparse_ocria.py`; optional extra `articlaw[ocria]` pinned exactly; explicit backend selection and a check that the effective backend matches; JSON output only.
- Run recognition in a worker subprocess with page batches, timeout and memory ceiling.
- An explicit install command that shows the licence notice, asks for confirmation and writes an audit event with version and hashes. No download at startup, import or first use.
- Manual benchmark script for pages per second and peak memory on the target laptop.

**Acceptance criteria.**
- Verification doc exists and is reviewed before adapter code merges.
- Base install and the `core-without-optional-deps` CI job pass with the extra absent.
- Contract tests with a fake LiteParse pass in CI; `requires_ocria` tests pass on a machine that has it.
- Parsing works with the network blocked; starting the app never touches the network.
- A backend mismatch raises an error rather than returning results.
- No weights or model cache are tracked by Git; versions and hashes are in docs/MODELS.md.
- WINDOWS-VALIDATED is claimed only after a run on the Windows laptop.

**Tests.**
- Contract tests with fakes; failure tests (not installed, model missing, timeout, crash, malformed JSON, empty result); offline test; no-download-at-startup test; optional integration tests on synthetic scans.

**Security requirements.**
- No shell invocation.
- Licence acknowledged by the owner before first use.
- Treat output as untrusted data.
- Confidence is advisory only.

### T-012 — Bank statement deterministic parser
**Risk tier:** R2 | **Depends on:** T-007, T-009, T-010, T-002 | **Spec:** MS §10 steps 3 to 6

**Objective.** Parse statements for known layouts without any AI.

**Scope.**
- `tools/bank_statement.py` with a template registry for the synthetic layouts: column boundaries, date formats (explicit, never guessed), debit/credit handling, multi-line narration, reference extraction.
- Amounts parsed via the money module from source text only.
- A `SourceRef` (MS §7.5) for every date, narration, reference, debit, credit and balance value.
- Unknown layouts return `UNKNOWN_LAYOUT`; no guessing.

**Acceptance criteria.**
- Baseline fixtures parse to rows identical to ground truth.
- Every value has provenance, including OCR-origin values via the fake engine.
- An unrecognised layout fails explicitly and creates no rows.

**Tests.**
- Golden tests per layout; provenance completeness test; unknown-layout test.

**Security requirements.**
- Narration text is untrusted: never evaluated, never used as a path or command.

### T-013 — Bank statement verification
**Risk tier:** R3 | **Depends on:** T-012 | **Spec:** MS §10 step 7, §11

**Objective.** Prove extracted rows are internally consistent, deterministically.

**Scope.**
- Rules: opening + credits - debits = closing; recomputed running balance row by row; date range and order; duplicate rows; debit and credit both set; missing pages by page continuity; multi-file continuity where inputs allow.
- Findings with severity (BLOCKER, WARNING, INFO), an `overridable` flag per rule (D-016), and references to rows and source pages.
- A broken balance chain on an OCR-origin page is a non-overridable BLOCKER.

**Acceptance criteria.**
- Altered digit, removed row, duplicated row, swapped debit/credit, altered balance and malformed date are each detected.
- All arithmetic is Decimal.
- Findings are reproducible and carry rule versions.

**Tests.**
- Fault-injection tests for each fault; clean-statement tests (no false positives); property tests on the identity.

**Security requirements.**
- No override path exists for non-overridable rules.

### T-014 — Review interface and Excel export
**Risk tier:** R3 | **Depends on:** T-013, T-006A, T-006B, T-004 | **Spec:** MS §10 steps 8 to 11, §12

**Objective.** Let a human review every row beside its evidence and export only when everything is resolved.

**Scope.**
- Minimal Streamlit dashboard bound to localhost: job list; review screen with source preview and highlighted boxes beside rows; flagged rows pinned first; per-row review state; exception resolution (typed reason for overridable BLOCKERs); keyboard-friendly actions.
- OCR-origin values flagged and requiring confirmation against the image.
- Export gate: refuse while any row is unreviewed or any BLOCKER is unresolved.
- Excel writer: six columns (date, narration, reference, debit, credit, balance), atomic write (temp file, verify, rename), manifest with hashes and versions.
- Narration text written as plain strings; cells beginning with `=`, `+`, `-` or `@` must never become formulas.

**Acceptance criteria.**
- Export is impossible with an unreviewed row or unresolved BLOCKER.
- The workbook for baseline fixtures matches the ground-truth workbook with no extra columns.
- A simulated crash during export leaves no partial file.
- The dashboard binds to 127.0.0.1 only (tested).
- Audit events cover review actions, overrides and export.

**Tests.**
- Export-gate tests; atomic-write crash test; formula-injection test; localhost-binding test; dashboard logic tests without a browser.

**Security requirements.**
- No content in logs.
- Overrides require a typed reason and an audit entry.

### T-015 — Golden tests and fault injection harness
**Risk tier:** R2 | **Depends on:** T-014, T-007 | **Spec:** MS §10 acceptance gate, §14

**Objective.** Make accuracy a measured, repeatable property and grow the evaluation set toward the W1 gate.

**Scope.**
- `eval/run_eval.py`, `eval/fault_injection.py`, a golden runner and metrics (rows matched, exceptions raised).
- CI runs the evaluation on synthetic data for every PR.
- Adding a fixture requires only a PDF and a ground-truth file. Track fixture count toward 30 across at least five layouts in PROJECT_STATUS.md.
- Private real or redacted-real evaluation runs locally from an ignored folder, never in CI or Git.

**Acceptance criteria.**
- Baseline output matches ground truth; every deliberately injected defect is detected.
- Evaluation is deterministic and runs in CI.
- The ignored private-evaluation path exists and is documented.

**Tests.**
- The harness is itself tested: a deliberately undetected fault makes the run fail.

**Security requirements.**
- No private data in CI artefacts or logs.

### T-016 — Telegram intake (optional interface)
**Risk tier:** R3 | **Depends on:** T-014, T-008 | **Spec:** MS §12

**Objective.** Allow owner-only file intake through Telegram into the same local pipeline.

**Scope.**
- `bot/telegram_bot.py`: numeric owner user ID allowlist from configuration; reject others with a minimal security log; download via the ingestion module; create a job; reply with job ID and status.
- Token from the environment; one configuration per machine; revocation steps documented. Optional auto-delete after pickup (off by default).
- Library choice with a licence check (record in docs/MODELS.md).
- The bot refuses to start if the owner ID is not configured.

**Acceptance criteria.**
- Unauthorised users create no job; the rejection is minimally logged.
- An accepted upload creates a local job and never approves or exports.
- Neither the token nor document content appears in logs (tested).
- Network access is mocked in tests.

**Tests.**
- Authorisation tests; token and content log scan; fail-closed start test.

**Security requirements.**
- Telegram is not an encrypted vault; this is stated in the bot's help text.

## 8. Phase 3 - Models (optional components)

### T-017 — Provider-independent LLM gateway
**Risk tier:** R3 | **Depends on:** T-005, T-004 | **Spec:** MS §6, §5

**Objective.** Implement the gateway so models can be swapped without touching workflows, with local-first routing.

**Scope.**
- `core/llm/`: types, `LlmProvider` protocol, registry, error taxonomy, capability detection, structured-output validation (strict Pydantic, one repair attempt), timeouts, bounded retries, audit events.
- Providers: `fake`, and `openai_compatible` with probed (not assumed) capabilities. Native adapters only when needed.
- Policy integration (T-005) and the approval record API with redacted preview rendering; UI wiring may follow.
- API keys by environment-variable name only; redacted in reprs, logs and audit.
- A shared provider contract test suite.

**Acceptance criteria.**
- Confidential data to a REMOTE provider is denied without a valid approval; a changed payload voids it.
- No fallback crosses the local/cloud boundary; a failure returns a typed error.
- The OpenAI-compatible adapter passes the contract suite against a local mock HTTP server.
- Keys never appear in logs, audit events or exception text (tested).
- A prompt-injection fixture cannot change routing, policy or tool access.

**Tests.**
- Contract suite; routing-table tests; timeout and retry tests; key-leak scan; injection fixtures.

**Security requirements.**
- Fail closed on unknown provider or sensitivity.
- No tool use by models.

### T-018 — BitNet.cpp provider (OPTIONAL)
**Risk tier:** R3 | **Depends on:** T-017 | **Spec:** MS §9, §19 (O-04 to O-06)

**Objective.** Add Microsoft BitNet.cpp as one optional local inference provider, after verifying what the pinned runtime really offers. Never a prerequisite.

**Scope.**
- Step 1, separate PR: docs/integrations/bitnet-cpp.md recording the pinned commit, Windows toolchain result (O-06), what interface exists (loopback server and/or CLI), whether output is constrained, model licence and hash, and the chosen option under MS §9.3.
- Step 2: `core/llm/providers/bitnet_cpp.py`, runtime manager (hash verification, health checks, supervision, process-tree kill), written install runbook under docs/runbooks. No vendored runtime, no submodule, no weights in the repository.
- Benchmark script `eval/bakeoff.py` (synthetic data) and a recorded report from the target laptop.
- Provider is disabled by default and enabled only by explicit configuration.

**Acceptance criteria.**
- Spike document merged and reviewed before adapter code.
- Contract suite passes against a fake child process in CI; core CI is green without the runtime.
- Non-loopback binding is refused; a hash mismatch refuses to load; a timeout kills the whole process tree (tested with the fake).
- Benchmark results exist for the 8 GB laptop; the owner decides whether the §9.6 gates are met. Failing them keeps the provider disabled.
- WINDOWS-VALIDATED only after running on the Windows laptop.

**Tests.**
- Fake-child-process contract tests; health-check tests; hash, timeout, malformed-output and loopback tests; optional `requires_bitnet` integration tests.

**Security requirements.**
- No `shell=True`; scrubbed environment; no elevation; pinned supply chain; never an authority for money, balances, GST, trademark or approvals.

### T-019 — Model-assisted structure identification for unknown layouts
**Risk tier:** R3 | **Depends on:** T-017, T-012, T-013 | **Spec:** MS §10 steps 4 and 5, §6.5

**Objective.** Let an optional model propose table structure for unknown layouts without trusting it.

**Scope.**
- Versioned prompt templates and a strict `LayoutProposal` schema (column boundaries and header roles by position).
- Parse using the proposal; compare with any deterministic parse; mismatch raises an exception row/finding.
- Feature off or provider unavailable results in the normal `UNKNOWN_LAYOUT` failure.

**Acceptance criteria.**
- No numeric value is ever taken from model output.
- Prompt-injection text in synthetic narration cannot alter the proposal handling or any gate.
- Works with the fake provider in CI; disabled state behaves exactly as before.

**Tests.**
- Fake-provider tests; injection fixtures; disagreement tests.

**Security requirements.**
- Document text is delimited as data inside prompts; outputs validated before use.

## 9. Phase 2/3 close - Windows validation and shadow mode

### T-020 — Windows validation, backup/restore and W1 shadow-mode readiness
**Risk tier:** R2 | **Depends on:** T-014, T-015 | **Spec:** MS §5, §10, §11, §17

**Objective.** Prove the W1 pipeline on the real Windows machines and prepare the two-week shadow run. Requires the laptop.

**Scope.**
- Documented Windows install; launch-time warning when device encryption cannot be confirmed.
- Backup and restore procedure and a restore test on a separate location; external storage of the audit head hash.
- Backup and restore of the T-006 job store (carried from design record section 11): use the maintenance mode flag, take a consistent copy, verify the audit chain and job store head after restore, and refuse to start workers on a mismatch.
- docs/SOPs/W1 and docs/runbook.md; shadow-mode log template (time saved, corrections, exceptions).
- Run the private evaluation locally. Update maturity labels honestly (WINDOWS-VALIDATED only where run).
- Before real client data: owner completes the pilot checklist, including the repository-visibility decision.

**Acceptance criteria.**
- A clean install works on each Windows machine.
- A restore test succeeds and is recorded.
- Shadow-mode instructions and metrics sheet exist; two-week run can begin.

**Tests.**
- Manual validation checklist recorded in a handoff file; automated checks where possible.

**Security requirements.**
- No client data in the repository, issues or coding chats at any step.

## 10. Phase 4 - W5 and W6

### T-021 — Invoice workflow (W5)
**Risk tier:** R3 | **Depends on:** T-020, T-017 | **Spec:** MS §3 (W5)

**Objective.** Extract and verify invoice fields in batches, reusing the W1 pipeline, review and export gate. Start only after W1 is proven in shadow mode.

**Scope.**
- Detailed scope is written by the architect at phase start. Expected: extraction (native, OCR, optional model-assisted layout), GSTIN format and checksum validation, duplicate detection, vendor matching, taxable value + tax = total, place-of-supply and tax-split flags, review and export.

**Acceptance criteria.**
- Golden and fault-injection tests pass; every row reviewed before export; provenance complete.

**Tests.**
- Golden, fault-injection, property tests for GSTIN and totals.

**Security requirements.**
- Same as W1; invoices are CLIENT_CONFIDENTIAL.

### T-022 — GST workflow (W6)
**Risk tier:** R3 | **Depends on:** T-021 | **Spec:** MS §3 (W6)

**Objective.** Prepare structured inputs and reconcile books, GSTR-1, GSTR-3B and GSTR-2B against the purchase register.

**Scope.**
- Detailed scope written at phase start; versioned rule packs with effective dates; verify the target utility's current schema at that time.

**Acceptance criteria.**
- Reconciliation findings reproducible; schema validation passes; review and export gates complete.

**Tests.**
- Golden cases, fault injection, schema validation tests.

**Security requirements.**
- No hard-coded rates or due dates; sources and dates recorded.

## 11. Phase 5 - W3, W2, W4

### T-023 — Net worth certificate (W3)
**Risk tier:** R3 | **Depends on:** T-022 | **Spec:** MS §3 (W3)
**Epic.** Detailed scope is written by the architect when the phase starts; do not pre-implement.

**Objective.** Draft from documented schedules with source references and a template manifest.

**Scope.**
- Detail at phase start.

**Acceptance criteria.**
- DRAFT watermark; signature and UDIN fields human-controlled; template versions recorded.

**Tests.**
- Template and schedule tests.

**Security requirements.**
- No automatic signing or UDIN.

### T-024 — Annual reports (W2)
**Risk tier:** R3 | **Depends on:** T-023 | **Spec:** MS §3 (W2)
**Epic.** Detailed scope is written by the architect when the phase starts; do not pre-implement.

**Objective.** Populate versioned templates with checks.

**Scope.**
- Detail at phase start.

**Acceptance criteria.**
- Balance sheet and retained-earnings checks; comparatives tied to approved sources.

**Tests.**
- Template, mapping and reconciliation tests.

**Security requirements.**
- Drafts remain DRAFT until a human approves.

### T-025 — Project report and CMA data (W4)
**Risk tier:** R3 | **Depends on:** T-024 | **Spec:** MS §3 (W4)
**Epic.** Detailed scope is written by the architect when the phase starts; do not pre-implement.

**Objective.** Deterministic schedules with cited sources.

**Scope.**
- Detail at phase start.

**Acceptance criteria.**
- Formulas verified; sensitivity scenarios; web facts cited with URL and date.

**Tests.**
- Formula and scenario tests.

**Security requirements.**
- Cite sources; label assumptions.

## 12. Phase 6 - W7, utilities, calendar

### T-026 — Trademark screening (W7)
**Risk tier:** R2 | **Depends on:** T-025 | **Spec:** MS §3 (W7)
**Epic.** Detailed scope is written by the architect when the phase starts; do not pre-implement.

**Objective.** Variants, possible classes and sourced queries.

**Scope.**
- Detail at phase start.

**Acceptance criteria.**
- Every result labelled preliminary, never legal clearance; query, source and date recorded.

**Tests.**
- Variant generator tests.

**Security requirements.**
- No claim of legal clearance.

### T-027 — Multi-currency amount formatter (U3)
**Risk tier:** R3 | **Depends on:** T-002 | **Spec:** MS §3 (U3)
**Epic.** Detailed scope is written by the architect when the phase starts; do not pre-implement.

**Objective.** Deterministic amount formatting.

**Scope.**
- Detail at phase start; may be pulled earlier because it depends only on T-002.

**Acceptance criteria.**
- Property-tested grouping, decimals and words.

**Tests.**
- Property tests.

**Security requirements.**
- Decimal only.

### T-028 — Live currency converter (U2)
**Risk tier:** R2 | **Depends on:** T-027 | **Spec:** MS §3 (U2)
**Epic.** Detailed scope is written by the architect when the phase starts; do not pre-implement.

**Objective.** Rates with source, cache and manual override.

**Scope.**
- Detail at phase start.

**Acceptance criteria.**
- Rate source and timestamp always shown; stale and overridden rates marked.

**Tests.**
- Cache and staleness tests with mocked network.

**Security requirements.**
- Network only for rates; no client data sent.

### T-029 — PDF compressor (U1)
**Risk tier:** R2 | **Depends on:** T-001 | **Spec:** MS §3 (U1), §13
**Epic.** Detailed scope is written by the architect when the phase starts; do not pre-implement.

**Objective.** Compress PDFs through an isolated backend.

**Scope.**
- Detail at phase start; licence check first.

**Acceptance criteria.**
- Preset and fallback behaviours tested; licence recorded.

**Tests.**
- Backend interface tests.

**Security requirements.**
- Backend licence reviewed before adoption.

### T-030 — Compliance due-date calendar
**Risk tier:** R2 | **Depends on:** T-025 | **Spec:** MS §3
**Epic.** Detailed scope is written by the architect when the phase starts; do not pre-implement.

**Objective.** Calendar module after the seven workflows; a small prototype may come earlier if architecture allows.

**Scope.**
- Detail at phase start.

**Acceptance criteria.**
- Rules carry effective dates and verified sources.

**Tests.**
- Rule-pack tests.

**Security requirements.**
- Sources recorded.

## 13. Phase 7 - Operational hardening

### T-031 — Operational hardening and licence audit
**Risk tier:** R2 | **Depends on:** T-020 | **Spec:** MS §17
**Epic.** Detailed scope is written by the architect when the phase starts; do not pre-implement.

**Objective.** Prepare for sustained internal use.

**Scope.**
- Detail at phase start.

**Acceptance criteria.**
- Dependencies and models licence-audited; restore test repeated; pilot checklist signed off.

**Tests.**
- Security and performance suites.

**Security requirements.**
- Review repository history and visibility before any pilot.

## 13A. Durable policy persistence (follow-up to T-005 and T-006, proposed)

T-032 is not part of the external agent track (section 13B). It does not block W1. Its dependency is T-006A only: it needs the migration runner, the job store and the audit-first writer, not a worker process. Migration versions are never pre-assigned (design section 3.3): each is allocated against the actual migration registry on `main` when the PR is prepared, must be unique and immutable, and the PR merging second takes the next free version. T-032 and T-006B may merge in either order without a collision, because neither refers to a literal version number; T-032's writes go through the same writer, so the maintenance check applies to them once T-006B has landed.

### T-032 — Durable policy persistence
**Risk tier:** R3 | **Depends on:** T-005, T-006A | **Spec:** MS §4.1, §5
**Objective.** Persist policy decisions and approvals so they survive restarts and are auditable. Follow-up that T-006 deliberately excludes.
**Scope.** Storage of policy state and approval records through the T-006 store; migrations; audit events. No new policy rules.
**Acceptance criteria.** Approvals and decisions survive restart; replay is idempotent; audit chain verifies; expired approvals are refused.
**Tests.** Temporary-database integration tests; tamper and expiry tests.
**Security requirements.** No content in rows; fail closed on missing or unreadable state.

## 13B. External agent access (parallel track, proposed)

**Status.** Proposed in v2.1 (D-039 to D-041, MS §20). Nothing here is implemented. None of T-033 to T-037 is a dependency of any W1 task and none may delay T-007 to T-020. Task IDs T-033 to T-037 are reserved for this track by the proposing PR; the owner confirms them by merging.

**Common security requirements (T-033 to T-037).** Strict input schemas for every tool; no arbitrary shell, unrestricted filesystem or direct database access; the policy gate (T-005) runs on every operation and fails closed; no cloud transfer without policy permission and explicit approval; no document or client content in logs; professional outputs stay DRAFT and need human review before export; external callers cannot approve or export-approve in the first contract; tests prove each bypass attempt fails; Articlaw job records are the source of truth.

### T-033 — Stable external tool contract (design)
**Risk tier:** R3 | **Depends on:** T-005, T-006A | **Spec:** MS §20
**Objective.** Define the stable, versioned operations and schemas through which any external agent may use Articlaw, independent of transport.
**Scope.** Document and (only if the owner then asks) type-define the operations. Candidate later operations such as submit job, bounded result reference and richer review or evidence summaries are explicitly out of the initial contract. Per D-044 (O-14 decided 19 Dec 2026) the initial contract is read-only and local-only: discover tools, job status and approved summaries. Define the **closed initial response allowlist** of operational metadata and non-client-identifying status information only (opaque job reference, workflow code, state and stage enumerations, created and last-changed timestamps, counts of pages, rows and open review items, validation outcome and error codes from fixed enumerations, system flags such as maintenance mode and schema version). The initial response must not contain client names or identifiers (including file names, client codes, PAN, GSTIN or TAN), raw documents or extracted document text, financial figures, bank, tax or account details, or unrestricted free-text fields (every string is an enumeration value, a fixed-format identifier or a timestamp; no narrations, notes, filenames or exception messages). An approved summary is a summary made only of allowlisted fields; **approval is not permission to return confidential client content**, and a human approval of a job, review or export never widens the allowlist. Also define authentication for local callers, error codes, size limits and the audit record for each call. Submit-job, result retrieval, approval and export-approval operations are not part of the initial contract; any expansion needs a separate privacy and security review.
**Acceptance criteria.** Contract reviewed by architect and security reviewer; the allowlist is closed, reviewed and contains no client data or free text, response schemas reject unknown fields, and canary tests prove client strings never appear in any response; local transport only and no network-reachable address; no submit, result-retrieval, approval or export-approval operation; every operation names its policy check; any expansion is recorded as needing a separate privacy and security review.
**Tests.** Schema examples validated; negative examples listed.
**Security requirements.** As common requirements; separate data-flow boundaries documented.

### T-034 — MCP server
**Risk tier:** R3 | **Depends on:** T-033, T-014 | **Spec:** MS §20
**Objective.** Expose the T-033 contract over MCP as a thin adapter over the shared core.
**Scope.** Server module with no business logic; schema validation; local transport only, no publicly exposed server, authentication as defined in T-033; audit of every call.
**Acceptance criteria.** Only contract operations exist; injected, oversized, malformed and path-traversal arguments are rejected; policy, audit and review gates cannot be bypassed; only status and allowlisted approved summaries are ever returned (no result bytes, documents or confidential financial data), and no state-changing, approval or export-approval operation is registered.
**Tests.** Negative security tests for each bypass route; contract tests; core-without-MCP-dependency CI job still passes.
**Security requirements.** Optional dependency, licence recorded in docs/MODELS.md before adoption; no secrets in logs.

### T-035 — Google ADK consumer validation
**Risk tier:** R2 | **Depends on:** T-034
**Objective.** Show a Google ADK agent can use the MCP server through the contract with every control intact. Uses synthetic data only; no native adapter unless a concrete gap is documented.
**Acceptance criteria.** Recorded run on synthetic data; controls not bypassed; gaps listed.

### T-036 — Microsoft Agent Framework consumer validation
**Risk tier:** R2 | **Depends on:** T-034
**Objective.** As T-035 for Microsoft Agent Framework.
**Acceptance criteria.** As T-035.

### T-037 — Claude and other compatible client validation (OPTIONAL)
**Risk tier:** R2 | **Depends on:** T-034
**Objective.** Validate Claude or another MCP-capable client only when a concrete client or requirement exists. Skipping it blocks nothing.
**Acceptance criteria.** As T-035.

## 14. First prompts

**T-000 is mainly an owner and architect task** (review, licence decision, settings). The first agent task is T-001.

Short brief for T-001 (give the agent this plus AGENTS.md, nothing else):

```
Task T-001: project skeleton, quality tooling and CI.
Read AGENTS.md and docs/TASKS.md entry T-001, and docs/IMPLEMENTATION_TASK_GUIDE.md section T-001.
Repository: ekam-baton/articlaw only. Branch: task/T-001-skeleton.
Allowed files: pyproject.toml, articlaw/, tests/, .github/workflows/, .env.example, .pre-commit-config.yaml.
Do not implement features, call AI or cloud APIs, or add data, secrets or databases.
Keep the diff small. Run the tests. Write docs/agent_handoff/T-001.md from the template.
Do not merge. Report: files changed, tests run and results, assumptions, limitations.
```

The reusable brief template is docs/agent_handoff/TASK_BRIEF_TEMPLATE.md.

*End of guide. Update through reviewed pull requests.*
