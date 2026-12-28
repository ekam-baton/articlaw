# T-009 design record: native PDF text extraction and page routing (Owner Decision Pack)

**Status: design record for the original T-009 scope. Phase 0 is merged (PR #33, `8d92936`) and its review is closed; phase 1a dependency adoption is merged (PR #35, `b4f66a2`) with D-046 ACCEPTED and both PDF pins. Phase 2 (worker/supervisor and atomic JobStore) is implemented and tested on `task/T-009-worker-jobstore` (commits `3ee4062`, `8d9c606`, `73e168c`) and is PR #37, open for independent R3 review, with CI run `52129131630` all three checks passing; it is not merged. T-010/T-012 remain separate. Candidate evidence remains historical.**

This design record is historical for the original scope; it contains no implementation code or schema. The 27 Dec 2026 updates supersede its phase status. The dependency adoption and `pyproject.toml` change are recorded in this PR and the ledger, not as edits to this design record.

**Decision status.** Several directions were already approved by the owner for documentation review only: the candidate dependency choice/records; the supervised-worker direction and stated limits; the `INGESTED -> EXTRACTED` mapping with OCR-pending pages (with the `EXTRACTED` definition below); the audit-first, single-SQLite-transaction approach in principle; the extraction API/payload boundary; T-012’s consumption gate; purge scope; the provisional payload limits; and the T-010 terminal-failure rule. Those approvals do not adopt dependencies or authorize implementation. Final schema, the JobStore commit hook/API, numeric limits, memory-cap values, platform/deployment details, purge/secure-erasure policy, and classifier thresholds remain proposals or unresolved questions. Every figure marked “candidate” or “provisional” is not fixed until measured and approved.

**Baseline (original):** `main` at `a2dfd6c4d8040dfa65a521a7851a1eb6c9f86513` (27 Dec 2026); T-007 is merged. T-008 is `MERGED` (PR #30 at `a2dfd6c`). T-009 is `CLAIMED` by Hermes on `task/T-009-worker-jobstore` for phase 2; phase 0 is merged at `8d92936`, phase 1a is merged at `b4f66a2`, and D-046 is ACCEPTED with both PDF pins adopted in PR #35. This increment implements the worker/supervisor and atomic JobStore path; its PR is open for R3 review and is not merged. Spec references are `MS §7.2`, `§7.3`, `§7.4`, `§7.5`, `§13`, and T-009/T-010/T-012 entries in `docs/IMPLEMENTATION_TASK_GUIDE.md`.

**Not in scope:** OCR implementation (T-010), OCRia/LiteParse (T-011), bank parsing (T-012), verification (T-013), review/export (T-014), retention/purge implementation (later task), or any dependency adoption at the original scope; the owner separately approved D-046 for T-009 phase 1.

### Phase 0 merge (27 Dec 2026)

PR #33 merged at `8d92936`: the dependency gate, extraction API, canonical payload, union-coverage classification, limit enforcement, pipeline, plan and tests are implemented. The phase 0 review is closed. T-009 remains incomplete: the worker/supervisor and atomic JobStore design remain, while T-010/T-012 stay separate. The ledger row is `CLAIMED` by Hermes on `task/T-009-dependency-adoption` (this PR); D-046 is ACCEPTED with both PDF pins adopted in this PR. At phase 0, D-046 was OPEN and no PDF dependency was adopted; the original design's candidate evidence and scope remain historical and unchanged.

### Phase 1 dependency adoption (27 Dec 2026)

Owner approved D-046: adopt `pdfminer.six==20260107` and `charset-normalizer==3.5.3`, both exact pins, with `charset-normalizer` explicitly pinned for reproducible installs. This PR adds both to the core dependencies, updates `requirements/runtime.lock`, adds a pyproject pin test, and lets the existing dependency gate and real pdfminer extraction tests run in CI. T-009 is `CLAIMED` by Hermes on `task/T-009-dependency-adoption`; the worker/supervisor and atomic JobStore design remains. This is the only dependency adoption in scope for T-009; OCR and worker work come after.

### Phase 2 worker/supervisor and atomic JobStore (27 Dec 2026, this increment)

The narrow increment from `3e8411c` adds `core/pdf/worker.py` (standalone JSON CLI, hash/size verification, limit enforcement, no JobStore or audit access) and `core/pdf/supervisor.py` (process isolation, wall-clock kill, typed failure mapping, one-job commit, resume/reconcile). `core/job_store.py` adds `commit_extraction`/`get_extraction`, `job_pages`/`job_payloads`, the audit-first single-SQLite transaction with page/payload hashes, idempotent replay/conflict, and `reconcile` stale-pending cleanup; `core/migrations.py` adds migration 3. The implementation follows design section 4/5: a failure commits a complete all-UNUSABLE page set and `FAILED` with no payload; success commits the complete page set plus a hash-verified payload and `EXTRACTED`. PR #37 is open with CI run `52129131630` all three checks passing; commits `3ee4062`, `8d9c606` and `73e168c`. Tests: 19 new atomic/supervisor/worker tests; 99 targeted pass; core-only 98 pass/1 skipped (reportlab eval-only); full suite 1420 passed/11 failed/28 skipped/22 errors versus clean baseline 1401/11/28/22, with the same 11 pre-existing failures. Not Windows/PRODUCTION validated; R3 review of the JobStore change is required before merge; T-010/T-012 are out of scope.

## 1. Candidate dependencies — historical evidence

The owner approved the candidate choice and records for documentation review only. The candidate is `pdfminer.six==20260107`, with `charset-normalizer==3.5.3`, reusing the existing core pins `cryptography==51.0.1`, `cffi==2.1.1`, and `pycparser==3.12`. None is adopted by this historical subsection; the owner later approved D-046 (see Phase 1). `pyproject.toml` is updated by the dependency adoption PR.

`pdfminer.six` release files — both downloaded and SHA-256 verified:

| File | Type | Size | SHA-256 | Upload |
|---|---|---:|---|---|
| `pdfminer_six-20260107-py3-none-any.whl` | wheel | 6,592,252 | `366585ba97e80dffa8f00cebe303d2f381884d8637af4ce422f1df3ef38111a9` | 2026-01-07T13:29:10Z |
| `pdfminer_six-20260107.tar.gz` | sdist | 8,512,094 | `96bfd431e3577a55a0efd25676968ca4ce8fd5b53f14565f85716ff363889602` | 2026-01-07T13:29:12Z |

Metadata: `Requires-Python >=3.10`; `License-Expression: MIT`; dependencies `charset-normalizer>=2.0.0`, `cryptography>=36.0.0`, and optional `Pillow; extra == "image"` (not adopted).

Shipped license file, identical in wheel and sdist:

`pdfminer_six-20260107.dist-info/licenses/LICENSE` — SHA-256 `f01e5d699a33766b5caf4a5099f2856aba4f3f75ea1df05dc0572b34b4bea8f2`

```text
Copyright (c) 2004-2016  Yusuke Shinyama <yusuke at shinyama dot jp>

Permission is hereby granted, free of charge, to any person
obtaining a copy of this software and associated documentation
files (the "Software"), to deal in the Software without
restriction, including without limitation the rights to use,
copy, modify, merge, publish, distribute, sublicense, and/or
sell copies of the Software, and to permit persons to whom the
Software is furnished to do so, subject to the following
conditions:

The above copyright notice and this permission notice shall be
included in all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY
KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE
WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR
PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR
COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR
OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE
SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
```

This is a factual license record, not legal advice. MIT attribution/notices need to ship with the application.

Runtime pins and target-platform artifact evidence:

| Package / version | Role | License | Target files verified |
|---|---|---|---|
| `pdfminer.six==20260107` | extraction library | MIT | both release files above; license hash above |
| `charset-normalizer==3.5.3` | transitive | MIT | cp311/cp313 Windows x64 and manylinux x86_64 wheels, `py3-none-any` wheel, sdist; license file hash `18577485d3704f1a479ded8e573c0976cfed315fd2fd17983fa988da4c2f70d1` |
| `cryptography==51.0.1` | transitive; already core | Apache-2.0 OR BSD-3-Clause | cp311-abi3 Windows x64, manylinux 2.17/2.28 x86_64, musllinux x86_64, sdist; license files `3e0c7c091a948b82533ba98fd7cbb40432d6f1a9acbf85f5922d2f99a93ae6bb`, `aac73b3148f6d1d7111dbca32099f68d26c644c6813ae1e4f05f6579aa2663fe`, `602c4c7482de6479dd2e9793cda275e5e63d773dacd1eca689232ab7008fb4fb` |
| `cffi==2.1.1` | transitive; already core | MIT-0 | cp311/cp313 Windows x64 and manylinux x86_64 wheels, sdist; license hash `5ba24ddc57067f9249add644c3afc41a5d6dc37e23433ef759d95df370b0af63` |
| `pycparser==3.12` | transitive; already core | BSD-3-Clause | wheel and sdist (complete 2-file release); license hash `0a9e78156ae8b96caf1b4f11ac2df424b83de29736f9e757630548a6272fdf90` |

Target-platform hashes used in the review:

- `charset_normalizer-3.5.3-cp311-cp311-win_amd64.whl` — `cd5422fd4f8a7859846c9289e310dd95c0d1890c31819667942753e510f88f69`
- `charset_normalizer-3.5.3-cp311-cp311-manylinux1_x86_64.manylinux_2_28_x86_64.manylinux_2_5_x86_64.whl` — `2a6f937e0b70133d1f826d0a253331b6fe1a4c874808cc12e16f2fb8177042f4`
- `charset_normalizer-3.5.3-cp313-cp313-win_amd64.whl` — `cb18428af7399e0a6f7e3b45f110d57a1a47cf07fd4b3ce50e2366d99a38959a`
- `charset_normalizer-3.5.3-cp313-cp313-manylinux1_x86_64.manylinux_2_28_x86_64.manylinux_2_5_x86_64.whl` — `656b9744bac4493561d28b56d7d646afd7a8471254ef7004d849aa8368020037`
- `charset_normalizer-3.5.3-py3-none-any.whl` — `96e268b0cbda016ac519513294fcd17032264085b600abaac58b93049477e132`
- `charset_normalizer-3.5.3.tar.gz` — `a250888753faa289e2997962fbb17c4960cbdb58575533ca6fceee68c224bdff`
- `cryptography-51.0.1-cp311-abi3-win_amd64.whl` — `4cff43c6fde29acf0466adca952a9be5832e08fc4486d2e2bc500578b15c4854`
- `cryptography-51.0.1-cp311-abi3-manylinux2014_x86_64.manylinux_2_17_x86_64.whl` — `aed7bd2c5880af4e8dca50e56433c2f796a024fd6320f6eec904e228fccecae9`
- `cryptography-51.0.1-cp311-abi3-manylinux_2_28_x86_64.whl` — `da039a0be9bf0d9f45d9993dc73335791f254049fb0acedf83b8af86d6dd99d4`
- `cryptography-51.0.1-cp311-abi3-musllinux_1_2_x86_64.whl` — `cd58d026106a02004e3ddb0e4c117ae6dcd84efb2db406d5732e6410580d5dc9`
- `cryptography-51.0.1.tar.gz` — `1f763c5bcb70bd3edcf94ba085ea576de3e1f8ca77703b7c06838a67762d7483`
- `cffi-2.1.1-cp311-cp311-win_amd64.whl` — `42f6930c31dc7f50732c9ae793c2786c7b6b044195967bbdde40bb9be81c4cc0`
- `cffi-2.1.1-cp311-cp311-manylinux2014_x86_64.manylinux_2_17_x86_64.whl` — `34e261f78cb6ceaaa36f42f2613f4380d94d9c759a9c73c769ee6e0247364632`
- `cffi-2.1.1-cp313-cp313-win_amd64.whl` — `1aa5645c30469b09530c4ebca77ebf8f17618293c58f8549cb1a543a50236e7d`
- `cffi-2.1.1-cp313-cp313-manylinux2014_x86_64.manylinux_2_17_x86_64.whl` — `a931079504ecc49efed7744c476a5c343a92fabf66dec2db95edb1b2fdc770e2`
- `cffi-2.1.1.tar.gz` — `dd31f52ea1086513bb9df30f8fcee9b8918323ae067a3d5b78bc826a000712be`
- `pycparser-3.12-py3-none-any.whl` — `a076f3f489b39b43ed13563a1dafe42447445bec2e294154ec5c57fcdda4c85e`
- `pycparser-3.12.tar.gz` — `f03387877eab82ce01bbdfd0ba7252ee55a90b1c708d5129e2ce915475cf1db6`

PyPI total file counts: `pdfminer.six` 2, `charset-normalizer` 172, `cryptography` 62, `cffi` 100, `pycparser` 2. This record verifies the release files and the target artifacts pip selects for CPython 3.11/3.13 on Windows x64 and Linux x86_64, plus sdists where applicable; it does not hash every platform-specific wheel for the large packages. The owner has not independently re-hashed the downloads.

## 2. Worker limits and honest platform limits

Owner-approved design direction for documentation review: a supervisor and a separate worker; supervisor wall-clock timeout; worker page/output caps; explicit typed failures; no partial commits.

The supervisor owns job state, audit, and commits. The worker performs PDF extraction in a separate process. The supervisor does not parse PDFs. The worker receives the staged input path/SHA-256, page cap, output caps, and deadline. It never executes document content.

Enforcement matrix — only the right-hand column is claimed:

| Control | Linux | Windows | Honest limit |
|---|---|---|---|
| Wall-clock timeout | Supervisor wait + process-group kill | Supervisor wait + Job Object time/user-time | Supervisor is authoritative; job user-time is not wall-clock |
| Kill tree | Process-group kill for children in the group; **best effort** | Job Object kill-on-close / terminate job for assigned tree | A POSIX child that calls `setsid` can escape the group; Windows assignment/nesting has caveats. Not a security sandbox |
| Page cap | Worker loop cap; pre-count is advisory | Same | Parser materializing pages needs memory containment |
| Output cap | Worker counters; exceed = job failure | Same | No silent truncation |
| Hard memory cap | cgroup v2 `memory.max`, only if available/delegated | Job Object memory limit, only if assignable | Not default from a subprocess. `RLIMIT_AS` is virtual address space, not RSS |
| CPU-time | `RLIMIT_CPU` is CPU-time; `cpu.max` is per-period bandwidth/quota, **not** total CPU-time | Job user-time is user CPU time, not wall-clock | Supervisor wall-clock is separate |
| Network isolation | Not enforced by subprocess; not claimed | Not enforced by subprocess; not claimed | A subprocess is not a network namespace/container/VM |
| Security sandbox | Not claimed | Not claimed | Process separation only |

A subprocess does not prevent network access and is not a sandbox. seccomp/landlock/AppContainer/container/VM controls, if required, are separate deployment controls and a separate security review.

For a hard memory cap: fail closed when the cap cannot be established. Linux cgroup v2 `memory.max` or Windows Job Object memory limit, if actually available and assignable. Do not run degraded while claiming a hard cap. The 1 GiB and 32-process values are **test candidates only**, to be measured before being fixed. If unavailable, use a typed `MEMORY_CAP_UNENFORCED` failure; no extraction under a false claim of a hard cap. Required tests: memory hog, very large page, timeout, child escape, kill/tree cleanup, no partial rows or payload, measured peak. Linux results do not transfer to Windows.

## 3. Extraction API, payload boundary, and provisional caps

Recommended boundary: a stable extraction API plus a hash-verified payload, not `job_pages` alone.

`core/pdf` models: `SourceRef` (input SHA-256, page, bbox units/origin or text span, origin `NATIVE`, library ID/version, schema version, optional confidence), `Word` (text, page, bbox, font/size, source ref), `PageExtraction` (page dimensions/rotation, words, text, decision, reasons, source ref), and `ExtractionResult` (input SHA-256, page count, library/version, schema version, pages, result hash). Canonical ordering and serialization must be deterministic; coordinates as integer thousandths or decimal strings, not ambiguous floats; `result_sha256` over canonical bytes.

T-012 consumes this API or the artifact, not PDFMiner internals. T-009 writes native results and `OCR`-pending page statuses. T-010 is the only writer of OCR-origin pages, in the same page/word schema. T-012 consumes only a complete, resolved result. T-009 does not run OCR.

Storage direction: a payload row keyed by `job_id`, with a stored SHA-256 and a read path that recomputes and compares it. If keyed by job ID rather than by hash, call it **hash-verified on read**, not content-addressed storage. If no payload is stored or the hash is not recomputed, it is only a recorded hash, not hash-verified. The audit event carries the same hash and is part of the hash-chained log; the job transition row references its audit entry.

This record proposes the data boundary, not a final schema. Final columns and table names are for the implementation PR after this design is approved.

Provisional limits — candidates only, to be measured on T-007 fixtures and a large synthetic job before fixing:

| Limit | Candidate |
|---|---:|
| Input size/page count (T-008 hard ceilings; honor effective per-job limits) | 250 MiB / 1,000 pages |
| Per-page payload | 4 MiB |
| Words per page | 200,000 |
| Total words | 2,000,000 |
| Total characters | 40,000,000 |
| Total extraction payload | 128 MiB |

The T-008 values are hard ceilings, not necessarily the configured limit for a job. T-009 must enforce the effective limits for each job and never exceed the T-008 hard ceilings.

Exceeding any limit is `OutputLimitExceeded` → job `FAILED`; no truncation and no incomplete payload published. T-010 will need separate OCR payload limits later; they are not part of T-009. The payload includes words, boxes, text, and provenance; measure JSON/MessagePack sizes and choose one after measurement.

## 4. Audit-first commit and atomic behavior

The owner accepted the audit-first, single-SQLite-transaction approach as a design direction for documentation review. The narrow JobStore change requires independent R3 review.

T-009 must not do three separate steps: audit first, insert pages, then transition. The existing job store is audit-first with a separate audit file and no shared transaction. T-009 needs a narrow commit hook or new store method that puts T-009 rows and the job transition in one SQLite transaction. If that cannot be atomic, T-009 must fail closed and not claim a commit.

Proposed commit sequence:

1. Create a `pending_ops` row with a random intent and current head.
2. Re-read the head; validate job state, input commitment, page count, and extraction payload hash.
3. Append the audit event with allowed fields: actor `worker`, action `job.transition.extracted` or `job.transition.failed`, object hashes for input, page set, and extraction (where applicable), outcome `ok` or `failed`. No document text, filenames, identifiers, or free-text reasons.
4. Insert/update complete page rows and the payload (or leave no complete payload on failure) in the same SQLite transaction; update job row/checkpoint; delete pending row; commit.
5. Append `job.store.committed` and set confirmation. If that fails, return `ConfirmationPending` and allow retry with the same idempotency key.

Crash behavior: an audit event without a committed row is reconciled/aborted only with positive evidence; a committed transition without confirmation is retried with the same key. No partial page set or partial word payload is presented as complete. If the payload is an external content-addressed file, write/fsync/rename it before the transaction; a failed commit leaves an unreferenced artifact for cleanup and no database reference.

Audit has only `actor`, `action`, `job_id`, `object_hashes` (at most 16, 64-hex values, restricted names), optional `override_reason`, and `outcome`. Page-level reasons stay in page rows as typed codes, not audit free text. The current `JobStore._write` does not carry T-009/T-010 payload hashes; the narrow hook is required.

Hash-verified wording: call the word payload hash-verified on read only if the payload is actually stored and the read path recomputes SHA-256 and compares it, with the audit/transition chain verified. If keyed by `job_id` rather than hash, that is hash-verified on read, not content-addressed. Otherwise it is a recorded hash only.

## 5. Failure and page-decision rules

The design commits a complete page-decision set atomically for a failed job, while keeping any incomplete word payload unavailable to T-012.

- The page set is one row for every input page `1..N`, including `NATIVE`, `OCR`-pending, and `UNUSABLE`. No page is dropped.
- `UNUSABLE` is a real page decision with a typed reason. If the page is not OCR-routeable, the job fails but the page row persists.
- If the worker dies before decisions are durable, the supervisor commits all pages as `UNUSABLE` with explicit reasons such as `worker_crashed` or `not_processed`; that is a complete but coarse set, not evidence of extraction. T-012 still refuses because the job is `FAILED` and no complete, T-012-consumable resolved extraction exists.
- If even the page count cannot be trusted, fail closed and do not claim a complete page set; that is not a normal extraction failure.
- A failed job has no complete, T-012-consumable resolved extraction. A partial/staged payload is not linked or published. An earlier native-only payload may remain after T-010 fails; T-012 must reject it because the job state is `FAILED` and the OCR pages are not resolved.
- T-009 commits page decisions and native payload on success; on failure it commits the complete page set and transitions `INGESTED -> FAILED`, with no complete, T-012-consumable resolved extraction.
- T-010 commits updated page rows and the updated payload on success; on terminal OCR failure it marks the failed page `UNUSABLE`, commits the complete page set, and transitions `EXTRACTED -> FAILED`, with no complete, T-012-consumable resolved extraction. An earlier native-only payload may remain, but T-012 must reject it because the job is `FAILED`.

**T-010 terminal-failure rule:** success requires every OCR-pending page to receive usable OCR output — a valid engine result with page boxes/provenance, no silent engine fallback, and passing T-010 usability checks. If any OCR-pending page ends in a terminal failure (not installed, model missing, unsupported, timeout, crash, malformed/empty result where text was expected), that page is marked `UNUSABLE`, the job transitions `EXTRACTED -> FAILED`, and T-012 is blocked. Partial OCR pages may be recorded as page decisions, but the run is not successful and the result is not consumable. A terminal OCR failure must never be described as a successful run while T-012 refuses it.

## 6. T-009 / T-010 state mapping and T-012 gate

`EXTRACTED` means **native extraction and page routing committed; OCR-pending pages may remain.** It does not mean every page’s text is OCR-resolved.

| Event | Page decisions | Job transition | T-012 |
|---|---|---|---|
| T-009 success, all pages `NATIVE` or `OCR`-pending | Complete page set + native payload | `INGESTED -> EXTRACTED` | Not until T-010 resolves OCR pages |
| T-009 failure | Complete page set, `UNUSABLE` where not classified | `INGESTED -> FAILED` | Refused |
| T-010 success, every OCR-pending page usable | Updated complete page set + updated payload | Remains `EXTRACTED`; no state change | Gate may pass if all other conditions hold |
| T-010 terminal OCR failure | Failed page(s) `UNUSABLE`; complete page set | `EXTRACTED -> FAILED` | Refused |
| T-013 verification | Unchanged | `VERIFIED -> NEEDS_REVIEW` only | Not T-012’s path |

No direct `NEEDS_REVIEW` from T-009 or T-010. `NEEDS_REVIEW` remains reachable only after `VERIFIED`.

T-012 consumption gate — all must hold:

1. job state is `EXTRACTED`, not `FAILED` or `INGESTED`;
2. zero OCR-pending pages;
3. every page has a final decision and, for OCR pages, usable OCR provenance;
4. the extraction payload exists, is complete, and is hash-verified on read;
5. the page set covers every input page and has no `UNUSABLE` page.

Otherwise T-012 refuses with a typed reason such as `OCR_PENDING`, `INCOMPLETE_EXTRACTION`, `UNEXTRACTED_PAGE`, `PAYLOAD_NOT_VERIFIED`, or `JOB_NOT_EXTRACTED`, and creates no rows. Page decisions alone are never a substitute for the word payload.

## 7. Purge scope

Later purge must include:

- `job_pages` rows;
- extraction payload rows/BLOBs;
- any external content-addressed payload artifacts;
- WAL, scratch, temp, and staging copies;
- related job/attempt artifacts.

Purge must delete these and verify absence/counts where practical. It must not claim secure erasure or backup deletion unless implemented and tested. Audit records what was deleted and when without document text, filenames, personal identifiers, or secrets; hashes/counts only if policy permits. Backup retention/restore remains T-020 and the owner’s retention policy.

## 8. Implementation checks this design implies (not implementation)

- Golden tests over T-007 fixtures: digital, image-only, garbled glyph mapping, malformed PDF, page-count mismatch, timeout, output cap, child escape.
- Determinism: same input yields same decisions/order/result hash.
- Threshold boundaries for every classifier rule; reasons recorded.
- Page bounds/units/origin tests; coordinate normalization.
- Complete page-set commit on success and on every failure path; no page dropped; no partial payload published.
- T-012 gate tests: OCR pending, failed job, `UNUSABLE`, unverified payload, missing page; all refused with typed reasons and no rows.
- Audit-first commit tests: audit-only crash, commit-without-confirmation, retry same key, conflicting key, no partial rows.
- Worker tests: wall-clock kill, process-group best-effort, Windows Job Object where available, fail-closed memory cap, no sandbox/network-isolation claim.
- Purge tests: rows, payload, WAL/scratch, related artifacts removed or verified absent; no secure-erasure/backup-deletion claim unless implemented and tested.

## 9. Unresolved questions

1. Final payload serialization (canonical JSON vs MessagePack) and final provisional limits after measurement.
2. Exact JobStore commit hook/API and its independent R3 review; whether T-010’s data-only update uses the same hook or a separate commit rule.
3. Windows Job Object assignment/nesting and memory-limit semantics on the target build; Linux cgroup v2 delegation/availability; hard-cap test results. Fail-closed policy if unavailable.
4. Whether the supervisor’s coarse `UNUSABLE` set for a worker crash is acceptable, or whether a more detailed durable page-decision staging design is required.
5. Purge/secure-erasure/backup policy; whether audit hashes of extraction payloads are permitted, or only counts/IDs.
6. T-010 baseline OCR engine / O-03 is not selected by T-009; T-010 will need its own engine decision. T-009 only routes pages.
7. Final page-classifier thresholds/configuration and their tests; whether thresholds are owned by T-009 or a shared policy module.
8. Full platform hash manifest not hashed for all 172/62/100 files; owner has not independently re-hashed downloads.

## 10. Approval requested

This PR applies the approved dependency adoption and the T-009 claim. D-046 is ACCEPTED and both pins are adopted; no further dependency approval is needed for that step. The remaining request is the worker/supervisor and atomic JobStore design, to be sent for independent R3 review; it is implementation work, not another dependency approval.
