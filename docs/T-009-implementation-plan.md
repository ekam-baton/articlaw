# T-009 implementation plan: phase 0 — dependency gate and extraction API

**Status: implementation plan for the T-009 work. This PR is a scoped first increment, not a claim that T-009 is complete.**

T-009 is `READY`/`CLAIMED` in the owner's ledger, but the repo `docs/TASKS.md` still shows `BACKLOG`/`PLANNED`. This plan does not edit shared ledger files while PR #33 is open. This increment does **not** adopt `pdfminer.six`, edit `pyproject.toml`, change `core/job_store.py`, add a migration, or implement T-010 OCR. The dependencies remain unadopted. No claim/ready/status field is changed by this plan.

## Why this is the first increment

The merged T-009 design fixes the candidate choice, the dependency evidence, the supervised-worker limits, the extraction boundary, the audit-first commit approach, the T-010 terminal-failure rule, the T-012 gate, and purge scope. It also says the final schema and JobStore hook are implementation decisions requiring R3 review. The owner's next instruction is to start with the dependency gate and implementation plan while keeping dependencies unadopted.

This increment therefore delivers the parts that can be verified without a dependency adoption:

1. a strict, fail-closed dependency gate;
2. deterministic word/box models and canonical hash-verified payloads;
3. a pure page-routing classifier and provisional limit validator;
4. a real pdfminer.six extraction path behind the gate, exercised locally and skipped in CI when the dependency is absent;
5. a written plan for the remaining JobStore/worker integration.

## 1. Dependency gate (implemented)

Required exact versions:

| Distribution | Pinned version |
|---|---:|
| `pdfminer.six` | `20260107` |
| `charset-normalizer` | `3.5.3` |
| `cryptography` | `51.0.1` |
| `cffi` | `2.1.1` |
| `pycparser` | `3.12` |

`core/pdf/dependency.py` checks all five distributions with `importlib.metadata.version()` and raises `PdfDependencyUnavailable` on a missing or mismatched package. There is no degraded mode and no “install at runtime” behavior. The gate runs at the start of extraction, not at import time, so `import core.pdf` remains possible without the optional packages.

`scripts/t009_dependency_gate.py` is the CLI check: exit `0` with a PASS and version list, exit `2` with a typed failure. It is intended to be run before extraction and in a future pre-install check.

## 2. Extraction API and payload (implemented)

- `core/pdf/models.py`: `BBox`, `SourceRef`, `Word`, `PageExtraction`, `ExtractionResult`; coordinates are integer thousandths with an explicit `scale` (1000 by default), page numbering is contiguous, page/word provenance is retained, each word carries optional PDFMiner `font_name`/`font_size` (first character in the word; `None` when unavailable), each word box is validated against the reported page rectangle including rotated pages, and `ExtractionResult` requires every word’s `source.input_sha256` to equal the result’s `input_sha256`.
- `core/pdf/payload.py`: canonical JSON (sorted keys, compact separators, UTF-8, no NaN/Infinity), SHA-256, and load-with-optional-expected-hash. A payload is hash-verified only when the read path recomputes and compares the hash.
- `core/pdf/classify.py`: deterministic `NATIVE`/`OCR` routing. No text layer, sparse text, or page coverage below the provisional `MIN_PAGE_COVERAGE` is OCR-pending. Coverage is the area of the union of word boxes clipped to the page rectangle, computed by a y-interval sweep so overlapping/repeated boxes are not double-counted; it replaces the old text-whitespace ratio so sparse hidden text on a large scanned-looking page is caught. Thresholds are provisional.
- `core/pdf/limits.py`: provisional per-page and total limits, including T-008 hard ceilings for input size/page count. Input size and expected page count are checked before parsing; per-page word/payload and cumulative word/character/payload counters are checked per page. Fail-closed on violation. The effective per-job limits must be honored; these are hard ceilings, not a claim that every job is configured at the ceiling.
- `core/pdf/extract.py`: lazy pdfminer.six path using `extract_pages`, LTChar/LTTextLine traversal, word grouping in thousandths (including vertical grouping for rotated text), and a typed `PdfExtractionError`/`PageCountMismatch`. It checks the input budget before parsing and enforces output caps incrementally. It does not execute document content and does not claim a sandbox or resource containment: the counters bound output/page counts, not parser memory or CPU, and the worker/supervisor is not implemented.
- `core/pdf/pipeline.py`: extraction → page reclassification → limit validation, with fail-closed errors. `PdfminerExtractor` is the real implementation; tests use a fake extractor for pipeline logic and the real path is covered by an opt-in test.

The payload is not yet persisted. This increment has no `job_pages`/`job_extractions` schema and no JobStore commit.

## 3. Migration registry (rechecked, not advanced)

On the implementation branch from latest `main`, the registry is:

1. `initial_job_store`
2. `job_inputs`

There is no version 3 and no assumption of one. If the eventual JobStore/data schema change lands, it will add a new migration only after rechecking the registry on the branch and will be reviewed by the independent R3 reviewer. This PR does not edit `core/migrations.py`.

## 4. Remaining implementation steps (not in this PR)

1. **Dependency approval and pyproject change (owner-gated):** add the approved pins, hash-lock or record the lock, then run the real extraction tests in CI. Until then, the real pdfminer tests skip and CI remains green without the dependency.
2. **JobStore atomic commit and schema (R3):** add `job_pages` and a hash-verified extraction payload table or equivalent; add a narrow JobStore commit hook that writes page rows, payload, and the job transition in one SQLite transaction; audit-first; no partial page set; failed T-009 commits a complete page decision set but no complete T-012-consumable resolved extraction; T-010 terminal OCR failure maps `EXTRACTED -> FAILED` with the failed page `UNUSABLE` and leaves T-012 blocked. The narrow JobStore change requires independent R3 review.
3. **Worker/supervisor:** supervisor wall-clock timeout; POSIX process-group kill best effort; Windows Job Object where available; page/output caps; typed failures; no partial commits. POSIX process-group cleanup remains best effort; no sandbox/network-isolation claim; hard memory cap fail-closed if it cannot be established; 1 GiB and 32-process remain provisional test candidates.
4. **T-010 integration:** OCR engine results use the same page/word schema; success requires every OCR-pending page usable; any terminal OCR failure makes the job `FAILED`; T-012 refuses `FAILED`/OCR-pending/`UNUSABLE`/incomplete/unverified payloads.
5. **T-012 gate and purge:** T-012 consumes only complete, hash-verified, fully resolved extractions; purge includes rows, payload, WAL/scratch/staging, and related artifacts, without secure-erasure/backup-deletion claims unless implemented and tested.

## 5. Verification matrix

- Dependency gate: exact versions pass; missing distribution fails closed; wrong version fails closed.
- Classifier: digital text, empty/whitespace, sparse text, low page coverage, overlapping/repeated boxes, sparse hidden text on a scanned-looking page, garbled glyph mapping, and rotated page coverage.
- Limits: input size and expected page count before parsing; words/page, per-page payload, total words, total characters, and total payload, incrementally and at final validation. All fail closed.
- Payload/Models: canonical determinism, round trip, payload hash mismatch rejection, non-finite rejection, and `ExtractionResult` rejection of word-source hash mismatch.
- Pipeline: fake extractor classification, pre-parse input/page-count checks, page-count mismatch, and incremental limit enforcement.
- Real pdfminer (when installed): digital fixture extracts words/boxes and NATIVE pages; scanned fixture routes to OCR-pending `no_text_layer`; a generated 90-degree-rotated PDF extracts with boxes validated against the swapped page dimensions.
- Full suite, `ruff check`, `ruff format --check`, and `mypy core/pdf` must pass. CI matrix is Python 3.11 and 3.13. In CI without the unadopted dependency, the real pdfminer tests skip; the rest run.

## 6. Explicit non-goals for this increment

- No `pyproject.toml` edit and no dependency adoption.
- No `core/job_store.py` change and no schema/migration change.
- No T-010 OCR engine, T-011 adapter, T-012 parser, or T-013 verification.
- No worker/supervisor process-tree implementation; no claim of sandbox, network isolation, or hard memory enforcement. The parser checks input/page/output counters but does not claim to be resource-contained.
- No secure-erasure or backup-deletion guarantee.

## 7. Risks / unresolved items

- pdfminer.six 20260107 word grouping is heuristic; vertical/rotated grouping and thresholds need fixture tuning.
- Final payload serialization (canonical JSON vs MessagePack) and exact limits need measurement.
- The effective per-job limit source is not yet persisted; T-008 currently records input size/page count and hard ceilings.
- Incremental caps bound output counters, not parser memory or CPU; a hostile parser path could still consume memory/CPU before a page cap is reached. The worker/supervisor is not implemented.
- JobStore hook/API and R3 review are unresolved by design.
- Windows memory/Job Object behavior is not validated here; T-020 covers Windows validation.
