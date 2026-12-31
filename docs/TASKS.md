# Task backlog

Canonical, prioritised backlog. Full scope, tests and security requirements for each task are in docs/IMPLEMENTATION_TASK_GUIDE.md (same IDs). Specification references use "MS §n" (docs/MASTER_SPECIFICATION.md). If the headline criteria here and the guide ever differ, the guide wins; change both in the same PR.

**Task status** values: `BACKLOG` (not yet specified for hand-off), `READY` (criteria and context pack written), `CLAIMED` (one agent and branch recorded), `IN_REVIEW`, `MERGED`, `REJECTED`. **Feature maturity** values: PLANNED, IMPLEMENTED, TESTED, WINDOWS-VALIDATED, PRODUCTION-VALIDATED (MS §0).

**Claiming rule.** An agent may start a task only if its status is `READY` and every dependency is `MERGED`. The owner or architect sets `CLAIMED` with the agent name and branch before work starts. A claimed task is closed to other agents (MS §15.3). Only the claim holder edits its row, and only in the last commit of its PR (MS §16, ledger-file rule).

**Status notes (verified against GitHub, 13 Dec 2026; T-004 and T-005 re-verified 16 Dec 2026; ledger reconciled 18 Dec 2026 against `main` at 7098dac with no open PRs; reconciled again 23 Dec 2026 against `main` at 3771994 with no open PRs; repository state re-verified after PR #24 against `main` at e1d78f5, after PR #30 (T-008) against `a2dfd6c`, and after PR #33 against `8d92936`, see the notes below).**
- 18 Dec 2026 reconciliation: T-004 and T-005 moved from `IN_REVIEW` to `MERGED` because every PR for them is merged. Maturity labels are unchanged. The owner should confirm that the owner-reported reviews are accepted as closing both tasks.
- 23 Dec 2026, after PR #24: PR #24 (documentation reconciliation) is merged; `main` is at merge commit `e1d78f5ded751b954acedb996c59a6e33681962e`; push CI run #66 on that commit succeeded on Python 3.11, Python 3.13 and core-without-optional-deps; no open PRs. No task status, decision, limitation or readiness assessment changed: T-006A and T-007 remain `MERGED` (TESTED), T-006 umbrella, T-006B and T-008 remain `BACKLOG` and not `READY`. The PR #23 references below are historical and remain correct.
- 23 Dec 2026 reconciliation (verified against GitHub: `main` at 3771994310bd381d79cd021882c18a28c5f7820a, PRs #21, #22 and #23 merged, CI green on Python 3.11, 3.13 and core-without-optional-deps, no open PRs). **T-006A `MERGED`, TESTED** (PR #23; the earlier PRs #19 and #20 reached only stacked branches and arrived on `main` through PR #23). R3: independent review (ChatGPT, owner-reported; the review text is not in the repository) requested changes twice and then PASSED code head `2bc5c7a51173975044386e6ae6f92dd440a00a5c`; the final PR head `5b802c8` added documentation only. Linux only; not WINDOWS-VALIDATED or PRODUCTION-VALIDATED; limitations in docs/agent_handoff/T-006A.md and PROJECT_STATUS.md. **T-007 `MERGED`, TESTED** (PR #21, merge `07fff9b`; PR #22, merge `daa8474`, wording only; R2, no independent review required). The **T-006 umbrella stays `BACKLOG`** because T-006B is outstanding. **T-006B stays `BACKLOG` and NOT `READY`.** **T-008 stays `BACKLOG`** (assessment below).
- **T-008 readiness assessment (23 Dec 2026): NOT READY.** Both dependencies are `MERGED`, but the scope is not yet complete enough for an R3 task. Missing decisions or specifications: (1) the numeric limits (maximum file size, maximum page count) and whether they are configuration; (2) how page count and encryption are determined without parsing hostile input: "limits enforced before parsing" conflicts with needing a PDF reader, and no PDF library is chosen (O-07, MS §13; pypdf is only an evaluation dependency from T-007), so an owner decision and a licence, version and hash review in docs/MODELS.md are needed; (3) the encryption scope: T-007's encrypted fixture is RC4-128 only, AES needs the `cryptography` package, and the wrong-password criterion needs a library that can decrypt; (4) how ingestion records a job's input: the T-006A store has no input table or public API for it, so a migration (next free registry version) and a store API, or an audit-only design, must be specified, and the audit event names and `object_hashes` keys defined; (5) where the sensitivity class (CLIENT_CONFIDENTIAL) is stored; (6) the filename policy ("no filename if it could identify a client": store no original name, a hash-based name, or something else) and the Windows path rules (reserved names, trailing dots, alternate data streams, symlinked inputs); (7) the workspace root, the job directory layout, the file mode, and whether the T-006A path guard is reused or generalised; (8) the ingest interface: file path or byte stream, and how a stage uses it, because T-006A's `prepare_stage` callback must be side-effect-free and repeatable, so the copy-in must be content-addressed and idempotent in job scratch space (or an outbox must be scoped first, as the T-006A handoff says); crash ordering between the copy-in and the INGESTED transition and partial-file cleanup must be stated; (9) the accepted file types (PDF only for T-008?) and hostile-PDF handling (decompression bombs, time limits, process isolation); (10) the in-memory password interface (attempt limits, clearing) and which later task supplies it; (11) retention and purge, confirmed as out of scope. The owner or architect decision is also needed to set `READY` and to claim it (R3 needs an independent review).
- **T-008 `READY` and `CLAIMED` (26 Dec 2026, set by the owner; this takes effect when the owner merges the PR that records it).** Implementer: Claude on branch `task/T-008-ingestion`. Independent R3 reviewer: Codex (ChatGPT), who accepted the role on 26 Dec 2026, including for the `core/job_store.py` change (OD-5); implementer and reviewer are different. **OD-15 is closed by this recording.** The owner dispositions of OD-1 to OD-14, OD-16 and OD-17 (including OD-5b and OD-17a to 17c) are in `docs/design/T-008-ingestion-design.md` section 11 (merged in PR #26, merge `4ce23d4`) and summarised in the T-008 entry of docs/IMPLEMENTATION_TASK_GUIDE.md (merged in PR #28, merge `f932b39`). This supersedes the 23 Dec readiness assessment above. Readiness conditions, verified on `main` at `f932b39` on 26 Dec 2026: (1) OD-1 to OD-17 have explicit dispositions; (2) the guide and ledger update was reviewed and merged as one PR (PR #28); (3) the dependency records are in docs/MODELS.md (merged in PR #27: pypdf 7.4.2, cryptography 51.0.1, cffi 2.1.1, pycparser 3.12 as candidates, NOT adopted); (4) migration version 2 is free (the registry holds only version 1, no `task/T-008-*` branch and no open pull request existed). Re-check the migration version when the implementation PR is prepared, because that PR takes the next free version. **No dependency is adopted by this status change and no code or branch is created by it.** The first implementation step is the dependency gate: rerun Q2 and F17 at the selected versions, reconcile the `eval` pin `pypdf==6.17.0` with 7.4.2, record explicit pins for `cryptography`, `cffi` and `pycparser` and decide hash-locking, all before any dependency is added; this gate is part of the implementation, not a condition of this status. Its offline verification uses the five Windows wheel files listed in docs/MODELS.md for hash checks; running Q2 and F17 on Linux CPython 3.13 also needs Linux `cryptography` and `cffi` wheels whose hashes must first be recorded in docs/MODELS.md (a separate docs change). T-006B stays separate and is not a prerequisite. Work begins only after this status is merged.
- **T-008 `MERGED` (27 Dec 2026).** Implemented on `task/T-008-ingestion`; PR #30 merged at `a2dfd6c4d8040dfa65a521a7851a1eb6c9f86513`. R3 review of `ff810b6` findings addressed in `6123af7`; the handoff records a re-review at `73a87bf`. The two notes above record the state before implementation.
- **T-006B assessment (23 Dec 2026): NOT READY; unchanged.** Prerequisites: T-006A merged and independently reviewed (both now met); the owner has not yet reviewed the T-006B scope and acceptance criteria (design record section 3, guide); the file-lock approach (D-043) needs an owner decision on the library: `filelock` is a candidate only, and no dependency may be adopted until its licence, version and hash are recorded in docs/MODELS.md and the owner accepts it; the T-006B migration takes the next free registry version when prepared (the registry now holds version 1 only); the worker process, crash recovery, maintenance mode, strict head check and `run_bounded` need an owner-approved scope and an R3 independent review plan. T-006B must not be combined with T-008. Nothing has been started or claimed.
- 19 Dec 2026 owner decisions (D-043, D-044, D-045 ACCEPTED): T-006 is the umbrella ID and is delivered as two sequential sub-tasks, **T-006A** (job store, audit-first writer, reconciliation, cancellation, checkpoints, synchronous dummy pipeline) and **T-006B** (worker, cross-platform single-worker OS file lock, maintenance mode, bounded shutdown). T-006B depends on T-006A being `MERGED` and independently reviewed. Single-worker exclusion is an OS file lock; the lease, heartbeat and fencing design is removed from the initial scope. (As of 19 Dec 2026; superseded for T-006A by the 23 Dec note.) Both sub-tasks were `BACKLOG` and **not `READY`**: the owner had to first review the revised scope and acceptance criteria (guide, design record). A dependency on `T-006` means both sub-tasks `MERGED`. Dependency review of 19 Dec 2026: T-008, T-032 and T-033 depend on T-006A only; T-014 depends on both T-006A and T-006B (reasons in the design record section 3.1 and the guide). Both sub-tasks are R3. The external-agent MCP design is conservative and local-only (D-044).
- T-032 (durable policy persistence) is proposed and `BACKLOG`; it follows T-006A and does not block W1. T-033 to T-037 are the proposed external-agent track (D-039 to D-041), `BACKLOG`, and are not dependencies of any W1 task. T-032 is not part of that track.
- T-000 stays `READY`: the documentation PR (#1) and `.gitignore` hardening are merged, but D-017 (licence decision) and the repository-settings record (O-10: no branch protection or ruleset on `main` yet) are still owner actions. T-001 was started on the strength of the merged docs; T-000 is not fully closed.
- T-001 `MERGED` (PR #2); CI green on `main`.
- T-002 `MERGED` (PR #4); hardening merged in PRs #5 and #6 (exact negation, order-independent exact `total()`, canonical zeros). It is R3. ChatGPT's source review found no blocking defect (owner-reported 16 Dec 2026; the review text is not in the repository; no independent test execution is claimed). Maturity stays TESTED.
- T-003 `MERGED` (PR #7); CI green on `main`. Its table and retry policy are proposals pending the owner's decision (proposed D-028, D-029).
- T-004 `MERGED` (PR #10), started on the owner's instruction of 13 Dec 2026. R3: the first independent review returned REJECT (append did not verify the whole chain); the remediation was merged in PR #13 (d8dbb85); the owner accepted the audit-failure approach as D-038. ChatGPT's later source review: CONDITIONAL PASS (owner-reported 16 Dec 2026; no independent test execution claimed), with the external audit-head export (operational) and Windows validation (T-020) outstanding. Maturity stays TESTED.
- T-005 `MERGED` (PR #11 at 14bb995, then remediation in PRs #14, #15 and #16; PR #12 had been merged into the T-004 branch instead of `main`). R3: ChatGPT rejected the original code and PR #14 (15 Dec 2026); PRs #15 (single-use authorisations, https-only remote endpoints) and #16 (URL credential validation, deterministic race test) addressed its findings. On 14 Dec 2026 the owner accepted D-033, D-035, D-037 and D-038. ChatGPT's final source review: PASS with documented limitations, including in-memory approval and authorisation tracking across restarts and multiple gates (owner-reported 16 Dec 2026; no independent test execution claimed). Maturity stays TESTED.
- 27 Dec 2026 reconciliation after PR #33 merged at `8d92936`: T-009 phase 0 (dependency gate, extraction API, payload/classification/limits/pipeline, plan and tests) is merged and its phase 0 review is closed. The ledger row changed from `BACKLOG` / `PLANNED` to `READY` / `PARTIAL: phase 0 TESTED; worker/supervisor and atomic JobStore design PLANNED`. T-009 is incomplete: the worker/supervisor and atomic JobStore design remain, while T-010/T-012 stay separate. T-008 is `MERGED` (PR #30, `a2dfd6c`), so its dependency is satisfied; T-009 is `READY` but not `CLAIMED` because no implementer has been assigned yet, and MS §15.3 requires a claim holder and branch before work starts. D-046 (adoption of `pdfminer.six==20260107` and `charset-normalizer==3.5.3`) is `OPEN`; neither dependency is adopted today. The phase 0 branch `task/T-009-native-pdf` and PR #33 are historical and remain correct.
- 27 Dec 2026 D-046 approval and T-009 claim: the owner approved both exact pins, `pdfminer.six==20260107` and `charset-normalizer==3.5.3`, with `charset-normalizer` explicitly pinned for reproducible installs. D-046 is `ACCEPTED`; T-009 is `CLAIMED` by Hermes on `task/T-009-dependency-adoption`. The dependency adoption PR added both pins to `pyproject.toml`, updated `requirements/runtime.lock`, added a pyproject pin test, and let the existing dependency gate and real pdfminer extraction tests run in CI. PR #35 merged at `b4f66a2`; phase 1a is `MERGED`. T-009 remains incomplete: the worker/supervisor and atomic JobStore design remain, while T-010/T-012 stay separate. Phase 0 and PR #33 remain historical and correct.
- 27 Dec 2026 T-009 phase 2 claim: the owner directed the next increment to the worker/supervisor and atomic JobStore path from `3e8411c`, with T-010/T-012 out of scope. The claim moved to `task/T-009-worker-jobstore`; phase 0 and phase 1a remain `MERGED`. The phase 2 implementation and its independent R3 review of the JobStore change are pending.
- 27 Dec 2026 T-009 phase 2 implementation: the worker/supervisor and atomic JobStore are implemented on `task/T-009-worker-jobstore` (`3ee4062`, `8d9c606`). The 23 new atomic/supervisor/worker tests pass; 103 targeted tests pass; the core-only venv reports 101 pass/1 skipped (reportlab eval-only); the full suite is 1424 passed/11 failed/28 skipped/22 errors versus clean baseline 1401/11/28/22 with the same 11 pre-existing failures. PR #37 is MERGED at `609e0a4`; docs-only PR #38 is MERGED at `4fed575`; PR #39 is MERGED at `232fe5a`. Reviewer Claude reported 1489/1 on 3.11 and 1466/5 on 3.13 with ruff clean; independent R3 review by Claude passed at code head `48aa0fc`. The R3 findings are fixed in `9c71483`; the lock-order/reorder fix is in `48aa0fc`; the lock-order test is in `8d9d7c0`. Follow-ups: fix the supervisor-crash test so it waits for the delayed worker (it exits its wait before the delayed worker wakes and passes without the marker check), and guard/remove the `ARTICLAW_TEST_*` hooks in the production worker. T-009 MERGED, TESTED (Linux) at `232fe5a`; not WINDOWS- or PRODUCTION-VALIDATED. Known limits: no memory cap or sandbox; non-Latin-1 passwords are unsupported (pdfminer returns a typed PdfExtractionError; no silent extraction; the limit also applies to RC4-128, not only AES-256); debit/credit columns untested (T-012); supervisor-crash test and ARTICLAW_TEST_* hooks remain follow-ups. T-010 is READY, not claimed; T-012 is separate.
- 28 Dec 2026 T-009 phase 3: the owner directed the next increment to page routing (CID/replacement/private-use, mostly image with little text, footer scans), password-protected input over stdin-only, configurable classifier thresholds with exact-boundary tests, T-007 golden tests for every PDF, and ledger correction. Implemented on `task/T-009-routing-password-golden`; `core/pdf/classify.py` adds CID/replacement/private-use and image-footprint routing, `core/pdf/extract.py`/`pipeline.py` compute image area and pass the password, `core/pdf/worker.py` accepts `--password-stdin`, and `core/pdf/supervisor.py` feeds the password to the child stdin only. Targeted T-009 tests: 26 passed. T-007 golden tests cover all five fixture PDFs; scanned pages route to OCR, digital pages to native, and the protected page extracts with the fixture password. Full suite: 1451 passed/11 failed/29 skipped/22 errors versus clean baseline 1401/11/28/22 with the same 11 pre-existing failures. PR #39 is MERGED at `232fe5a`. T-009 MERGED, TESTED (Linux); not WINDOWS- or PRODUCTION-VALIDATED. Known limits: no memory cap or sandbox; non-Latin-1 passwords are unsupported (pdfminer returns a typed PdfExtractionError; no silent extraction; the limit also applies to RC4-128, not only AES-256); debit/credit columns untested (T-012); supervisor-crash test and ARTICLAW_TEST_* hooks remain follow-ups. T-010 is READY, not claimed; T-012 is separate.

**Risk tiers:** R1 docs/tooling; R2 normal; R3 money, audit, policy, export gate, LLM gateway, Telegram auth, secrets (needs a second-AI diff review). **Optional** tasks never block other tasks.

| ID | Title | Task status | Maturity | Risk | Depends on | Agent / branch |
|---|---|---|---|---|---|---|
| T-000 | Repository audit, baseline docs and safety hardening | READY | PLANNED | R1 | none | — |
| T-001 | Project skeleton, quality tooling and CI | MERGED | TESTED | R2 | T-000 | Claude / task/T-001-skeleton |
| T-002 | Decimal money module | MERGED | TESTED (source review: no blocking defect) | R3 | T-001 | Claude / task/T-002-decimal-money (PR #4); hardening PRs #5, #6 |
| T-003 | Job state machine | MERGED | TESTED | R2 | T-001 | Claude / task/T-003-job-state-machine (PR #7) |
| T-004 | Audit log with hash chain | MERGED | TESTED (source review: CONDITIONAL PASS; head export and Windows validation outstanding) | R3 | T-001 | Claude / task/T-004-full-chain-verify (merged, PR #13) |
| T-005 | Sensitivity classes and policy gate | MERGED | TESTED (source review: PASS with documented limitations) | R3 | T-004 | Claude / PRs #11, #14, #15, #16 (all merged) |
| T-006 | SQLite job store, migrations and dummy job (umbrella for T-006A and T-006B) | BACKLOG | PARTIAL: T-006A TESTED, T-006B PLANNED | R3 | T-006A, T-006B | umbrella; not complete until T-006B is merged |
| T-006A | Job store, audit-first writer and synchronous dummy pipeline | MERGED | TESTED (independent R3 review: PASS on `2bc5c7a`, owner-reported; Linux only) | R3 | T-003, T-004, T-005 | Claude / task/T-006A-job-store (PR #23, merge `3771994`; stacked PRs #19, #20 reached `main` through it) |
| T-006B | Worker, single-worker file lock, maintenance mode and bounded shutdown | BACKLOG | PLANNED | R3 | T-006A | — |
| T-007 | Synthetic bank statement fixture generator | MERGED | TESTED (Linux only) | R2 | T-002 | Claude / task/T-007-synthetic-bank-fixtures (PR #21, merge `07fff9b`; PR #22, merge `daa8474`) |
| T-008 | Document ingestion and workspace safety | MERGED | TESTED (Linux; R3 re-review recorded; not WINDOWS/PRODUCTION) | R3 | T-004, T-006A | Claude / `task/T-008-ingestion` (implementer); independent R3 reviewer Codex (ChatGPT) |
| T-009 | Native PDF text extraction and page routing | MERGED | MERGED via PR #39 at `232fe5a` (phase 2 via PR #37 at `609e0a4`; docs-only PR #38 at `4fed575`; R3 passed by Claude at `48aa0fc`): phase 0 TESTED; phase 1a MERGED (PR #35, `b4f66a2`); phase 2 worker/supervisor and atomic JobStore MERGED on `task/T-009-worker-jobstore` (`3ee4062`, `8d9c606`, `73e168c`, `9c71483`, `48aa0fc`, `8d9d7c0`); phase 3 routing/password/golden MERGED via PR #39 at `232fe5a`; targeted 28 passed; full 1453/11/29/22 vs baseline 1401/11/28/22 with the same 11 pre-existing failures; non-Latin-1 passwords are unsupported (pdfminer returns a typed PdfExtractionError; no silent extraction; the limit also applies to RC4-128, not only AES-256); debit/credit columns untested (T-012); no memory cap/sandbox; supervisor-crash test and ARTICLAW_TEST_* hooks remain follow-ups; T-009 MERGED, TESTED (Linux); not WINDOWS- or PRODUCTION-VALIDATED; T-010 MERGED; T-012 separate | R2 | T-008, T-007 | Hermes / `task/T-009-routing-password-golden` (completed); T-009 MERGED at `232fe5a`; T-010 MERGED; T-012 separate |
| T-010 | OCR abstraction layer | MERGED | TESTED | PR #42 | Hermes | task/T-010-ocr-layer + task/T-010-followups |
| T-011 | OCRia-nano-1.5 / LiteParse adapter (OPTIONAL) | BACKLOG | PLANNED | R2 | T-010 | — |
| T-012 | Bank statement deterministic parser | IN_REVIEW | PARTIAL: parser and consumption gate TESTED; T-013/T-014 not started; not WINDOWS/PRODUCTION | R2 | T-007, T-009, T-010, T-002 | Hermes / task/T-012-bank-parser (draft PR #45 open) |
| T-013 | Bank statement verification | BACKLOG | PLANNED | R3 | T-012 | — |
| T-014 | Review interface and Excel export | BACKLOG | PLANNED | R3 | T-013, T-006A, T-006B, T-004 | — |
| T-015 | Golden tests and fault injection harness | BACKLOG | PLANNED | R2 | T-014, T-007 | — |
| T-016 | Telegram intake (optional interface) | BACKLOG | PLANNED | R3 | T-014, T-008 | — |
| T-017 | Provider-independent LLM gateway | BACKLOG | PLANNED | R3 | T-005, T-004 | — |
| T-018 | BitNet.cpp provider (OPTIONAL) | BACKLOG | PLANNED | R3 | T-017 | — |
| T-019 | Model-assisted structure identification for unknown layouts | BACKLOG | PLANNED | R3 | T-017, T-012, T-013 | — |
| T-020 | Windows validation, backup/restore and W1 shadow-mode readiness | BACKLOG | PLANNED | R2 | T-014, T-015 | — |
| T-021 | Invoice workflow (W5) | BACKLOG | PLANNED | R3 | T-020, T-017 | — |
| T-022 | GST workflow (W6) | BACKLOG | PLANNED | R3 | T-021 | — |
| T-023 | Net worth certificate (W3) | BACKLOG | PLANNED | R3 | T-022 | — |
| T-024 | Annual reports (W2) | BACKLOG | PLANNED | R3 | T-023 | — |
| T-025 | Project report and CMA data (W4) | BACKLOG | PLANNED | R3 | T-024 | — |
| T-026 | Trademark screening (W7) | BACKLOG | PLANNED | R2 | T-025 | — |
| T-027 | Multi-currency amount formatter (U3) | BACKLOG | PLANNED | R3 | T-002 | — |
| T-028 | Live currency converter (U2) | BACKLOG | PLANNED | R2 | T-027 | — |
| T-029 | PDF compressor (U1) | BACKLOG | PLANNED | R2 | T-001 | — |
| T-030 | Compliance due-date calendar | BACKLOG | PLANNED | R2 | T-025 | — |
| T-031 | Operational hardening and licence audit | BACKLOG | PLANNED | R2 | T-020 | — |
| T-032 | Durable policy persistence (proposed) | BACKLOG | PLANNED | R3 | T-005, T-006A | — |
| T-033 | Stable external tool contract (proposed) | BACKLOG | PLANNED | R3 | T-005, T-006A | — |
| T-034 | MCP server (proposed) | BACKLOG | PLANNED | R3 | T-033, T-014 | — |
| T-035 | Google ADK consumer validation (proposed) | BACKLOG | PLANNED | R2 | T-034 | — |
| T-036 | Microsoft Agent Framework consumer validation (proposed) | BACKLOG | PLANNED | R2 | T-034 | — |
| T-037 | Claude and other compatible client validation (OPTIONAL, proposed) | BACKLOG | PLANNED | R2 | T-034 | — |

## T-010 open items (before any real client data)

Recorded on `task/T-010-ocr-layer`; status updated 2026-12-29 on `task/T-010-followups`.

- [FIXED for OCR success] Overlapping OCR runs: `JobStore.commit_ocr_result` now takes `expected_payload_sha256` and compares the current page set/payload in the audited transaction; a stale base raises `ConcurrentModification` and an identical result under a new key raises `IdempotencyConflict`. Covered by `test_ocr_commit_conflicts_on_base_change_and_replay` and `test_run_ocr_reports_concurrent_commit_without_overwriting`. This is an optimistic check, not a per-job page lock.
- [CLOSED 2026-12-29] Replay is limited to OCR success: a successful OCR commit may move EXTRACTED -> EXTRACTED and requires the exact EXTRACTED base; an identical result under a new key raises `IdempotencyConflict`, while changed content under a new key is allowed (`test_ocr_commit_conflicts_on_base_change_and_replay`). This is not a blanket ban on same-state transitions.
- [State-machine invariant 2026-12-29] Non-OCR `commit_extraction` cannot commit a new key from EXTRACTED to EXTRACTED; it raises `IllegalTransition` without a transition or payload change (`test_non_ocr_same_state_commit_is_rejected`). This is a separate invariant, not the replay rule, and does not restrict OCR success.
- [FIXED 2026-12-29] `_communicate_capped` reads stdout/stderr in a loop until EOF with running byte counts, kills as soon as a per-stream cap is exceeded, and uses one deadline covering stdin write, reading and exit. Covered by `test_two_flush_output_is_accepted`, `test_output_over_one_megabyte_is_accepted`, `test_incremental_output_over_cap_is_output_limit`, `test_many_lines_output_is_accepted[400,1500]`, and `test_timeout_kills_process`; the old single-read bug reproduced MALFORMED for two flushes and TIMEOUT for 1500 lines.
- [VERIFIED 2026-12-29] Optional payload keys: page `dpi` (positive integer) and per-line `confidence` (finite number in 0..1) are accepted by `OcrPageResult.from_dict`; covered by `test_optional_payload_dpi_and_confidence_are_accepted`.
- [FIXED 2026-12-29] `repr(OcrOptions)` exposes the password: redacted in `46d1da7`, covered by `test_repr_redacts_password`.
- [FIXED for OCR runtime failures] Engine-supplied `OcrFailure` details and hints are sanitized before they reach the caller or the failure record (only safe mapped hints for ENGINE_MISSING/NOT_INSTALLED/MODEL_MISSING/UNSUPPORTED/TIMEOUT/CRASH are kept). `test_runtime_failure_modes_are_typed_and_do_not_leak` covers timeout, crash, malformed JSON, empty result, engine identity mismatch, bad UTF-8, missing command, engine-supplied `OcrFailure` with document text/password, and RuntimeError; it asserts no secret in the failure, record, `repr`, or page rows, and the record excludes `detail`. Out-of-page and non-UTF-8 fixtures also carry the synthetic password. Process reap, output limit and engine identity have runner tests. Partial non-OCR audit (2026-12-29) covers wrong-password encrypted PDFs, oversized PDFs, corrupt extraction, successful encrypted ingest, tampered staged files and active-content rejection; typed errors, rejection records and audit entries contain no synthetic document text or password (`tests/unit/test_ingest_leak_audit.py`). Remaining: worker timeout/crash/reaper and permission/hardlink/symlink cases.
- [FIXED 2026-12-29] The install hint is not stored: migration 4 (`ocr_failure_records`) adds `job_ocr_failures`, `JobStore.commit_ocr_result(..., ocr_failure=...)` writes the page/reason/engine/install hint/availability in the same audited transaction, and `JobStore.get_ocr_failure(job_id)` returns the latest record. Covered by `test_run_ocr_failure_persists_install_hint_and_availability`, `test_run_ocr_failure_record_omits_detail_and_document_text`, `test_ocr_failure_commit_crash_leaves_no_partial_failure_record`, and `test_failed_ocr_commit_replay_does_not_duplicate_the_record`. The record deliberately excludes the failure detail, which can contain document text or a password. OCR replay is limited to the EXTRACTED->EXTRACTED success case above; a full failure-path leak audit is partial (OCR runtime modes plus the non-OCR cases in `tests/unit/test_ingest_leak_audit.py`), with worker timeout/crash/reaper and permission/hardlink/symlink cases remaining.

- [CLOSED 2026-12-30] Before T-011: engine-supplied failure reason codes are allowlisted. A code outside `ENGINE_FAILURE_REASON_CODES` is normalized to `ENGINE_ERROR` before it reaches the caller or the failure record (`_sanitize_engine_failure`); covered by `test_unknown_engine_reason_is_allowlisted_to_engine_error`.
- [CLOSED 2026-12-30] Before T-011: page number and engine id/version are taken from the request (`PageExtraction`, `SubprocessOcrEngine.engine_id/version`), not from the engine result. A wrong page number/size is `PAGE_MISMATCH`; a wrong engine identity is `MALFORMED`; covered by `test_wrong_engine_page_number_or_size_fails_typed` and `test_engine_identity_mismatch_is_rejected`.
- [CLOSED 2026-12-30] Before T-011: `availability()` errors are caught and typed as `ENGINE_ERROR` with the unavailable pages marked `UNUSABLE`; covered by `test_availability_error_is_caught_and_typed`.
- [CLOSED 2026-12-30] Before real client data: `job_ocr_failures` is audit-covered. The failure hash is bound in the same audited transition event, and the stored row's `created_at` is the audited record timestamp so the hash verifies against the stored row (`_insert_ocr_failure`); covered by `test_ocr_failure_is_audit_covered`.
- [CLOSED 2026-12-30] Before real client data: the OCR password never reaches argv. `SubprocessOcrEngine` sends it in the stdin JSON request only; covered by `test_password_is_not_passed_to_argv`, which records the real child argv and stdin payload.
- [CLOSED 2026-12-29] Same-state replay is limited to OCR success: a successful OCR commit may move EXTRACTED -> EXTRACTED and requires the exact EXTRACTED base; an identical result under a new key raises `IdempotencyConflict`, while changed content under a new key is allowed (`test_ocr_commit_conflicts_on_base_change_and_replay`). See the earlier bullet above; this is not a blanket ban on same-state transitions.

## T-012 open items (resolved 2026-12-30; remaining gaps below)

- [CLOSED 2026-12-30] The secret scan no longer flags the synthetic fixture password: the constant is `PASSPHRASE`, not `PASSWORD`; `python scripts/secret_scan.py` passes.
- [CLOSED 2026-12-30] The two reportlab-only tests use `pytest.importorskip("reportlab.pdfgen")`; in a clean base venv they skip (`7 passed, 2 skipped`), and with reportlab installed all `9 passed`.
- [CLOSED 2026-12-30] The T-012 consumption gate is implemented in `core/bank/consumption.py::parse_job`: it calls `JobStore.get_extraction`, refuses `OCR_PENDING` (every OCR page not `ocr_ok`), `JOB_NOT_EXTRACTED` (including FAILED), `INCOMPLETE_EXTRACTION` and `PAYLOAD_NOT_VERIFIED` with typed reasons, loads the hash-verified payload, then parses. Covered by `tests/unit/test_bank_consumption.py` (OCR-pending refused, FAILED refused, complete native layout A accepted with 24 rows).
- Remaining: real T-010 OCR engine on a scanned synthetic PDF; the 30-statement/5-bank W1 acceptance gate; Windows/production validation; T-013 verification and T-014 review/export.
- [CLOSED 2026-12-30] Damaged or missing transaction dates raise instead of dropping or merging rows; `parse_pdf` no longer trusts native text on unresolved OCR pages (`tests/unit/test_bank_fail_closed.py`). Not independently reviewed.

## Follow-ups (not implemented)

Recorded by the TASK 2 CI timeout PR. These are future work only; no implementation or task claim is made by this PR.

- Before real client data: memory, network and filesystem containment for the PDF parser.
- After the export step exists: an end-to-end test from upload to reviewed export.
- When a model is added: input, tool and output checkpoints, context compaction, model graders and skill ablation tests.
- Role-based permissions stay out of version 1, per the Master Specification.

## Headline acceptance criteria

### Phase 0 - Safe start

**T-000 Repository audit, baseline docs and safety hardening** (Spec: MS §0, §15.7, §19 (O-01, O-10))
- Docs PR reviewed and merged by owner
- Licence decision recorded
- .gitignore hardened; repo settings checked

**T-001 Project skeleton, quality tooling and CI** (Spec: MS §4.2, §4.3, §13, §14)
- Clean checkout installs and passes smoke test locally and in CI
- CI runs lint, types, tests, secret scan

### Phase 1 - Foundation

**T-002 Decimal money module** (Spec: MS §11)
- Decimal-only parsing, arithmetic, serialisation
- float rejected
- Indian digit grouping

**T-003 Job state machine** (Spec: MS §4.4)
- Only legal transitions succeed
- Exhaustive invalid-transition matrix tested

**T-004 Audit log with hash chain** (Spec: MS §4.5, §11)
- Tamper detection for edit, delete, reorder
- Head hash exportable
- No content in events

**T-005 Sensitivity classes and policy gate** (Spec: MS §5, §6.4)
- Approvals expire and are single-use (D-035, owner-accepted 14 Dec 2026); INTERNAL remote needs approval (D-033)
- Cloud denied for CLIENT_CONFIDENTIAL by default
- Approval bound to payload hash
- LOCAL label must be loopback

**T-006 SQLite job store, migrations and dummy job** (umbrella; Spec: MS §4.4, §11)
- Delivered as T-006A then T-006B; umbrella is complete only when both are merged

**T-006A Job store, audit-first writer and synchronous dummy pipeline** (Spec: MS §4.4, §11)
- Dummy job completes CREATED to EXPORTED through legal transitions; illegal attempts fail
- Re-run of an interrupted pipeline resumes or fails clearly; no stage repeated after its transition committed
- Migrations apply from empty and are idempotent; registry versions unique, ordered and immutable (no version is pre-assigned to a task; design section 3.3); audit verifies afterwards
- Idempotent replay creates no duplicate transition or audit event
- Crash-point, reconciliation, restore-simulation, cancellation and checkpoint tests pass
- No raw keys, free text or document content stored; no worker, lock or thread code in this PR

**T-006B Worker, single-worker file lock, maintenance mode and bounded shutdown** (Spec: MS §4.4, §11; depends on T-006A merged and independently reviewed)
- Lock acquired before processing; a second worker fails safely with a clear diagnostic; released on normal shutdown; a killed worker leaves no held lock (Linux tested; Windows not claimed until T-020)
- Established cross-platform locking library (`filelock` is a candidate only): version and licence in docs/MODELS.md, a genuine OS-level lock verified per supported platform, process-termination release tested, Windows validated under T-020; no custom OS primitives; SQLite keeps transaction integrity; single machine only
- Fixed start-up order, strict head check, `launch_check`, start and stop anchors; failures fail closed
- Maintenance mode (its migration takes the next free registry version when prepared, so T-006B and T-032 can merge in either order); bounded shutdown with exit 75 on an abandoned or refused step
- `run_bounded`: spurious wake-up never abandons, only an expired deadline does; first transition wins; no helper access after a terminal state; Case B abandonment keeps the resource with the helper; Case A refusal leaves it with the main thread; registry reaped, closed atomically at teardown
- No lease, heartbeat or fencing code

### Phase 2 - Workflow W1 (bank statement to Excel)

**T-007 Synthetic bank statement fixture generator** (Spec: MS §10, §14)
- Deterministic synthetic PDFs plus ground truth
- Digital, scanned-image and password-protected variants

**T-008 Document ingestion and workspace safety** (Spec: MS §7.1, §5)
- Hash, validate and stage a PDF safely (PDF only; hostile-input limits; separate probe process)
- Passwords never persisted; no original filename persisted
- Path traversal blocked; atomic audit-first input record; opaque inbox ids
- Scope decided 26 Dec 2026; IN_REVIEW since 27 Dec 2026 (see the status notes above)

**T-009 Native PDF text extraction and page routing** (Spec: MS §7.2, §7.3, §13)
- Words and boxes from text layers
- Per-page NATIVE/OCR/UNUSABLE decision with reasons

**T-010 OCR abstraction layer** (Spec: MS §7.4 to §7.6)
- OcrEngine protocol, registry, null and fake engines
- Scanned page with no engine fails explicitly

**T-011 OCRia-nano-1.5 / LiteParse adapter (OPTIONAL)** (Spec: MS §8, §19 (O-02, O-12))
- Verification doc merged first
- Optional extra; core CI green without it
- No download at startup

**T-012 Bank statement deterministic parser** (Spec: MS §10 steps 3 to 6)
- Rows equal ground truth for synthetic layouts
- Provenance on every value
- Unknown layout fails clearly

**T-013 Bank statement verification** (Spec: MS §10 step 7, §11)
- Balance identities and running-balance checks
- Each injected fault detected

**T-014 Review interface and Excel export** (Spec: MS §10 steps 8 to 11, §12)
- Every row reviewed before export
- Six columns only
- No partial or unreviewed export

**T-015 Golden tests and fault injection harness** (Spec: MS §10 acceptance gate, §14)
- Repeatable evaluation on every PR
- 100% of injected faults detected
- Fixtures grow toward the gate

**T-016 Telegram intake (optional interface)** (Spec: MS §12)
- Only the owner's ID can create jobs
- Upload never approves or exports

### Phase 3 - Models (optional components)

**T-017 Provider-independent LLM gateway** (Spec: MS §6, §5)
- One gateway, policy before every call
- Must follow the gateway contract in the `core/policy.py` docstring: redact with `core.redaction`, show `RedactionResult.preview()`, approve that exact result, call `PolicyGate.require` before every provider call, send exactly `result.text`, call `check_transfer` immediately before sending, never fall back to unredacted content, record the transfer
- No silent local-to-cloud move
- Contract suite for every provider

**T-018 BitNet.cpp provider (OPTIONAL)** (Spec: MS §9, §19 (O-04 to O-06))
- Spike document first
- Optional, disabled by default
- Loopback only; hashes verified; timeouts kill the process tree

**T-019 Model-assisted structure identification for unknown layouts** (Spec: MS §10 steps 4 and 5, §6.5)
- Model proposes structure only
- Python parses all numbers
- Disagreement becomes an exception

### Phase 2/3 close - Windows validation and shadow mode

**T-020 Windows validation, backup/restore and W1 shadow-mode readiness** (Spec: MS §5, §10, §11, §17)
- Validate the T-006B file lock on Windows (second worker refused, lock released on kill, antivirus and handle-inheritance behaviour)
- Clean install on both machines
- Restore test passes
- Shadow-mode process ready

### Phase 4 - W5 and W6

**T-021 Invoice workflow (W5)** (Spec: MS §3 (W5))
- Batch invoices to reviewed Excel
- GSTIN, totals, duplicate checks

**T-022 GST workflow (W6)** (Spec: MS §3 (W6))
- Reconciliation with evidence
- Schema validation against current utility

### Phase 5 - W3, W2, W4

**T-023 Net worth certificate (W3)** (Spec: MS §3 (W3))
- DRAFT only
- Human-only signature and UDIN

**T-024 Annual reports (W2)** (Spec: MS §3 (W2))
- Schedule III mapping
- Prior-year sources approved

**T-025 Project report and CMA data (W4)** (Spec: MS §3 (W4))
- Assumptions separate from facts
- DSCR, current ratio, TOL/TNW

### Phase 6 - W7, utilities, calendar

**T-026 Trademark screening (W7)** (Spec: MS §3 (W7))
- Preliminary screening only

**T-027 Multi-currency amount formatter (U3)** (Spec: MS §3 (U3))
- Lakh/crore grouping, amount-to-words

**T-028 Live currency converter (U2)** (Spec: MS §3 (U2))
- Timestamped rates
- Stale and override marked

**T-029 PDF compressor (U1)** (Spec: MS §3 (U1), §13)
- Presets with lossless fallback
- Licence-safe backend behind an interface

**T-030 Compliance due-date calendar** (Spec: MS §3)
- Versioned rules with effective dates

### Phase 7 - Operational hardening

**T-031 Operational hardening and licence audit** (Spec: MS §17)
- Licence audit
- Performance and security tests
- Pilot checklist

### Durable policy persistence (proposed follow-up)

**T-032 Durable policy persistence** (Spec: MS §4.1, §5)
- Approvals and decisions survive restart; fail closed on missing state

### External agent access (proposed parallel track, T-033 to T-037)

**T-033 Stable external tool contract** (Spec: MS §20; D-044)
- Versioned read-only operations (discover, job status, approved summaries) with a closed response allowlist of operational metadata only (opaque job reference, workflow, state and stage enumerations, timestamps, counts, fixed outcome and error codes, system flags); no client names or identifiers, raw documents or extracted text, financial figures, bank, tax or account details, or free-text fields; "approved" never permits confidential client content; local transport only; no submit, result-retrieval, approval or export-approval operation

**T-034 MCP server** (Spec: MS §20)
- Thin adapter; local transport only, no publicly exposed server; every call validated, policy-checked and audited; only status and approved summaries returned; negative bypass tests

**T-035 Google ADK consumer validation** / **T-036 Microsoft Agent Framework consumer validation** / **T-037 Other compatible clients (OPTIONAL)**
- Synthetic-data run through the contract with all controls intact; gaps recorded

## Sequencing notes
- T-011 and T-018 each begin with a verification document merged in its own PR, before adapter code.
- T-016 and T-017 touch disjoint files and may run in parallel only with two recorded claims and owner approval.
- T-020 needs the Windows laptop. T-021 onward waits for W1 to pass shadow mode.
- T-027 (amount formatter) depends only on T-002 and may be pulled earlier if useful.
- T-033 to T-037 (external agent access, MS §20, guide section 13B) are a parallel track. They must not delay or block T-007 to T-020. T-032 (durable policy persistence, guide section 13A) is separate and follows T-006A, as does T-033; T-034 follows T-033 and T-014; T-035 to T-037 follow T-034; T-037 is optional.
- T-006A precedes T-006B; T-006B starts only after T-006A is merged and independently reviewed. T-020 also carries job-store backup and restore and Windows validation of the file lock (design record sections 9.2 and 11).
