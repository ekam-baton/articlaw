# T-008 design record: document ingestion and workspace safety (Owner Decision Pack)

**Status: DRAFT design record for independent review. Nothing here is implemented, accepted or approved.** It changes no task status: T-008 stays `BACKLOG` and is NOT `READY`. It adopts no dependency and edits no shared ledger, decision record or implementation file. It is a proposal for the owner and the independent reviewer; every "recommended" item below is a proposal until the owner decides. **Revision of 26 Dec 2026:** four independent-review findings are resolved and the owner's dispositions are recorded in §11. The document is still a design proposal: nothing is implemented, no dependency is adopted, the dispositions are not yet entered in docs/DECISIONS.md, and T-008 stays `BACKLOG` and NOT `READY`.

Prepared 23 Dec 2026 (revised 26 Dec 2026 after independent review and recorded owner dispositions) against `main` at `d923d6f` (PR #25 merged; T-006A and T-007 merged). Spec references use "MS §n" (docs/MASTER_SPECIFICATION.md); the task entry is in docs/TASKS.md and docs/IMPLEMENTATION_TASK_GUIDE.md (T-008, R3, depends on T-004 and T-006A, both `MERGED`). This record answers the eleven open questions of the T-008 readiness assessment in docs/TASKS.md (23 Dec 2026 note) and keeps their numbering (Q1 to Q11).

**Not in scope of this record or of T-008:** T-006B (worker, file lock, maintenance mode, bounded shutdown; separate task, must not be combined), text extraction (T-009), OCR (T-010), any approval or export path, retention and purge (Q11), cloud or remote processing.

## 1. Baseline facts verified in the source (not taken from descriptions)

| # | Fact | Where verified | Consequence for T-008 |
|---|---|---|---|
| F1 | An audit event carries only `actor`, `action`, `job_id`, `object_hashes`, `override_reason`, `outcome`. Every `object_hashes` value must be 64 lowercase hex characters (a SHA-256). There is no numeric or free-text field. At most 16 hashes. | `core/audit.py` `_object_hashes`, `_HASH_RE`, `MAX_OBJECT_HASHES` | A size, page count or filename cannot be written to the audit log as such. They can only appear as part of a hash (a commitment). |
| F2 | Hash names must match `[a-z][a-z0-9_]{0,47}` and may not contain "password", "passwd", "passphrase", "secret", "token", "apikey", "credential", "privatekey", nor the segments `pan`, `otp`, `pin`, `cvv`, `pwd`, `key`. | `core/audit.py` `_FORBIDDEN_COMPACT`, `_FORBIDDEN_SEGMENTS` | Names such as `input_sha256` are allowed. A password hash name is refused by the audit schema itself. |
| F3 | `JobStore` reconcile treats every audit action beginning `job.` that it does not know as `JobStoreCorruptError("unknown job event")`. Actions that do not begin `job.` are ignored by the store. | `core/job_store.py` `_reconcile_plan` (`startswith("job.")`, final `else` branch) | A new T-008 audit action must NOT start with `job.` unless the store is deliberately extended. |
| F4 | A transition event must carry exactly the hashes `idem`, `request`, `lastc`, `intent` (plus `rsn` for reasons). `_check_row_against_audit` compares that exact key set. | `core/job_store.py` `_check_row_against_audit`, `_EVENT_KEYS_WITH_REASON` | Binding input data into the INGEST transition event (Option A below) changes R3-reviewed code and must be re-reviewed. |
| F5 | `advance_stage(job_id, Stage.INGEST, key=, actor=)` moves CREATED to INGESTED and records a checkpoint. It takes no input data. T-006A therefore allows INGESTED to be reached with no recorded input. | `core/job_store.py` `_STAGE_PAIRS`, `advance_stage` | Nothing in T-006A proves that an INGESTED job has an input. T-008 or T-009 must close that gap (see §5.4). |
| F6 | `run_pipeline(..., prepare_stage=cb)` calls `cb(stage)` with only the `Stage`. The callback must be side-effect-free, may repeat, is never called for EXPORT, and offers no post-commit hook. The T-006A handoff says a durable outbox must be scoped by the owner before real external side effects. | `core/dummy_pipeline.py` docstring | The ingest design must not rely on a post-commit hook. It must keep the transition at-most-once and the preparation repeatable. |
| F7 | The job store schema has no input, size, page-count, sensitivity or filename column. Migrations are a registry (`core/migrations.py` `MIGRATIONS`, one entry, version 1); a new task takes the next free version and never edits an applied one. | `core/migrations.py`, design record T-006 §3.3 | Recording an input needs a new migration (version 2 unless T-032 merges first) and a store API. |
| F8 | `guard_db_path(workspace, db_path)` is public in `core.job_store` but is specific to one database file (it also checks `-wal`/`-shm`). It rejects `..`, symlinks at any component, hard links and non-regular files, and the check-then-open race is narrowed, not closed. | `core/job_store.py` | A generic workspace path guard for job directories does not exist yet. |
| F9 | `core.policy.Sensitivity` has PUBLIC, INTERNAL and CLIENT_CONFIDENTIAL. Cloud is denied for CLIENT_CONFIDENTIAL by default. Nothing stores a sensitivity per job yet. | `core/policy.py` | T-008 must persist the class (Q5). |
| F10 | Job ids are `"j" + 31 hex` (derived from the create key), 32 characters, ASCII. | `core/job_store.py` `_job_id_for_create` | A job id is a safe, short directory name on every OS. |
| F11 | The only PDF libraries in the repository are evaluation-only pins in the `eval` extra: `pypdf==6.17.0` (package metadata: BSD-3-Clause), `reportlab==5.0.1`, `Pillow==13.0.0`, `openpyxl==3.1.5`. The base package has no runtime dependency. CI has a `core-without-optional-deps` job. | `pyproject.toml`, docs/MODELS.md | Any PDF reader used by T-008 is a new dependency (recorded as core, §11) and needs the AGENTS.md rule 13 review. |
| F12 | The T-007 encrypted fixture is RC4-128 (`layout_a_protected_001`, documented synthetic password). AES is not covered. | docs/agent_handoff/T-007.md, limitation 2 | AES fixtures are needed (Q3). |
| F13 | Observed in the sandbox with pypdf 6.17.0 and in-memory synthetic PDFs: `PdfWriter.encrypt(..., algorithm=)` produced RC4-128, AES-128 and AES-256; a wrong password returned `0` (`NOT_DECRYPTED`) and the right one a non-zero value (`2`, because the test used one password as both user and owner password) for all three. With the `cryptography` package blocked from import, RC4-128 and AES-128 still decrypted (pure-Python paths) and AES-256 raised `DependencyError`. These are observations from one run, not a licence or hash review. | experiment, 23 Dec 2026 (no files written) | AES-256 needs the `cryptography` package. Packages' licences are as reported by installed metadata only (see §10). |
| F14 | A reader must decrypt before `PdfReader.pages` works, so the page count of an encrypted PDF is available only after a successful decrypt with pypdf (the page-tree `/Count` could be read raw, but that is hostile-parser territory). | pypdf behaviour observed | Page-limit enforcement for encrypted files happens after authentication (Q1, Q2). |
| F15 | **Compressed PDFs hide their structure from a raw scan.** A 654-byte synthetic PDF written with object streams, whose catalog carries an `/OpenAction` with a `/JavaScript` action, contains neither `/OpenAction` nor `/JavaScript` in its raw bytes (`/ObjStm` is present). In an uncompressed file, writing the action name as `/Java#53cript` also defeats a raw byte scan. pypdf 6.17.0 resolved both files and reported the action type `/JavaScript` (it decodes the object stream and normalises the `#xx` escape). | experiment, 23 Dec 2026, in memory; the sample was built with `pikepdf`, which is NOT a dependency and NOT proposed | Active-content detection cannot be done by a raw scan and cannot avoid decoding object streams (Q9). |
| F16 | **Which streams a reader decodes.** With a spy on `pypdf.generic.EncodedStreamObject.get_data`, opening the object-stream sample, counting its pages and reading the catalog decoded exactly three streams, typed `/XRef`, `/XRef`, `/ObjStm`. No page content stream, image or font was decoded. | same experiment | "Never decode streams" is false for compressed PDFs; "decode only cross-reference and object streams, never page content, images, fonts or attachments" is accurate and testable (Q9). |
| F17 | **Library limits and recovery behaviour observed at pypdf 6.17.0.** `pypdf.filters` defines per-filter output caps (for example `ZLIB_MAX_OUTPUT_LENGTH = 75_000_000`); decoding a 200 MiB Flate bomb (about 0.2 MB compressed) raised `LimitReachedError`. `PdfReader(strict=False)` opened a file with a wrong `startxref` by silently rebuilding the cross-reference table (it only logged "incorrect startxref pointer" and "parsing for Object Streams"); `strict=True` raised `PdfReadError("Broken xref table")`. A 100 000-deep nested array under `sys.setrecursionlimit(1000)` raised `PdfReadError`. | same experiment | These are version-specific library behaviours, not guarantees. The enforcement table in Q2 uses them only where a named test pins them at the chosen version. |

## 2. Decision matrix (summary)

"OD" means an explicit owner decision is required (numbered in §11). Detail for each row is in §3.

| Q | Issue | Recommended solution (short) | Main alternative | New dependency? | Migration? | Owner decision |
|---|---|---|---|---|---|---|
| Q1 | Numeric limits | A frozen `IngestLimits` config object; defaults 100 MiB, 300 pages; hard ceilings 250 MiB, 1000 pages that configuration cannot exceed; zero bytes always rejected; the four probe limits (200 000 objects, depth 32, 20 s, 512 MiB) are fixed caps in code that configuration may lower but never raise | Fixed constants | no | no | OD-1 (values) |
| Q2 | Limits "before parsing" vs needing a parser | Two tiers: byte-level checks with the standard library only; then a structural probe in a separate subprocess (process separation with timeout kill; not a sandbox, see Q2a) that decodes only cross-reference and object streams. Each limit is classified (our code, parser-level, OS, best effort) and only limits with a named test are called enforced (Q2 table) | In-process pypdf; or raw-byte heuristics only | pypdf (OD-3) | no | OD-2 (isolation), OD-3 (library) |
| Q3 | Encryption and wrong passwords | Support what the chosen library decrypts, require `cryptography` for AES-256, reject unsupported schemes explicitly, add synthetic RC4, AES-128 and AES-256 fixtures | RC4 and AES-128 only (no extra dependency) | `cryptography` (OD-4) | no | OD-4 |
| Q4 | How input is recorded | Option A: one atomic, audit-first writer call that performs the INGEST transition and writes the input row, bound by a commitment hash in the audit event | Option B: separate `ingest.*` audit events plus table; Option C: audit-only | no | yes (version 2) | OD-5 |
| Q5 | Where CLIENT_CONFIDENTIAL is stored | A `sensitivity` column in the new `job_inputs` row, included in the commitment; always `client_confidential` at ingestion; never changed by T-008 | A column on `jobs` | no | same migration | OD-6 (confirm) |
| Q6 | Filename policy and Windows paths | Persist NO original filename anywhere; the stored name is derived from the content hash; a supplied name is only validated, then dropped | Store a hashed or user-supplied label | no | no | OD-7 |
| Q7 | Workspace root, layout, mode, guard reuse | Explicit required root, fixed layout `jobs/<job_id>/input|scratch`, 0700/0600 on POSIX, a new generic guard in `core/ingest/paths.py`, `guard_db_path` untouched | Refactor `guard_db_path` into a shared helper | no | no | OD-8 |
| Q8 | Ingest interface and callback boundary | Stream-based API; uploads saved by an opaque `InboxId` interface (no path-taking function); stage content-addressed into the job's private directory BEFORE the commit, idempotently; the commit is the single audit-first writer call; no post-commit step is needed | Outbox; stream-only with no inbox | no | no | OD-9, OD-16 |
| Q8a | Inbox resource and retention policy | Required owner-set `InboxPolicy` (aggregate bytes, pending count), `REJECT_NEW` when full, read-only `inbox_list` and `inbox_report` to identify abandoned, redundant and partial uploads, explicit `inbox_discard` only, no automatic deletion | Auto-expiry; evict-oldest; a DB table; no inbox | no | no | OD-17 |
| Q9 | Accepted types and hostile PDFs | PDF only; reject active content found by an all-object structural scan (decoding only xref and object streams); anything not conclusively inspected is rejected (`InspectionIncomplete`); no claim of general malware detection | Accept images and spreadsheets now; raw scan | no | no | OD-10 |
| Q10 | Password interface | Opaque in-memory secret, never persisted, passed to the probe over a pipe; ONE attempt per call; T-008 claims NO attempt limit (a counter cannot be made effective here); what happens after a restart is an explicit decision | A persisted per-job counter as a labelled non-security speed bump | no | no | OD-11, OD-12 |
| Q11 | Retention and purge | Out of scope; keep everything under one job directory so a later purge is one audited deletion | Include purge | no | no | OD-13 (confirm) |

## 3. Per-question analysis

Each question has the eight requested parts: (1) the issue, (2) recommended solution, (3) alternatives, (4) security, (5) compatibility including Windows, (6) dependencies and migration, (7) required tests, (8) owner decision.

### Q1. Numeric limits

1. **Issue.** The guide requires size and page-count limits and "oversized files" rejected, but gives no numbers and does not say whether they are configuration.
2. **Recommendation.** `IngestLimits(max_bytes, max_pages, ...)` is a frozen dataclass passed explicitly (no environment lookup, no global). Proposed defaults, NOT derived from measurement: `max_bytes = 100 MiB`, `max_pages = 300`. Hard ceilings in code that a configuration cannot exceed: 250 MiB and 1000 pages. A zero-byte file is always rejected. Values below the ceilings are allowed, values above fail construction. Four further probe limits live in the same object and are **fixed caps for the first implementation**, not owner-configurable upward: maximum indirect objects 200 000, maximum catalog and page-tree recursion depth 32, probe wall-clock timeout 20 s, probe memory 512 MiB (applied only where the OS supports it; see the Q2 table). Their defaults equal their caps. A configuration may set a lower value (a value of zero or below is rejected); a value above the cap fails construction, exactly as for bytes and pages. Like every figure here the caps are proposals, NOT derived from measurement. Raising one later needs a reviewed design change, not a configuration edit. The caps do not change what is enforced: the enforced-versus-best-effort classification of each limit is the Q2 table, and the memory cap in particular stays Linux-only.
3. **Alternatives.** Fixed constants (simpler, but a firm with large scanned statements needs a code change); no ceiling (rejected: a hostile or buggy caller defeats the purpose).
4. **Security.** The size cap is enforced while streaming (never trusting a declared length), so a hostile source cannot fill the disk. Ceilings stop a misconfiguration becoming a denial of service.
5. **Compatibility.** Pure Python; identical on Windows. Memory limits are OS-dependent (Q2).
6. **Dependencies / migration.** None.
7. **Tests.** Boundary tests at max-1, max, max+1 bytes and pages; zero bytes; configuration above any ceiling or fixed cap (bytes, pages, objects, depth, timeout, memory) raises, a lower value is accepted and a non-positive value raises; limit enforced on a stream of unknown length that keeps producing data; a limits object cannot be mutated.
8. **Owner decision.** OD-1: confirm or change the defaults, the ceilings and the fixed probe caps (disposition recorded in §11).

### Q2. "Limits enforced before parsing" versus the need for a PDF reader

1. **Issue.** The guide says limits are enforced before parsing and PDFs are hostile input, but page count and encryption cannot be known without reading PDF structure, and no PDF library is chosen (O-07, MS §13). MS §13 lists pdfplumber/pdfminer.six, pypdfium2 and pypdf as candidates for native extraction, to be decided "in T-009".
2. **Recommendation (two tiers).**
   - **Tier 1, no parser, standard library only.** Size cap (while streaming), zero-byte check, magic bytes: `%PDF-` within the first 1024 bytes (the PDF specification tolerates leading bytes), a plausible `%%EOF` marker in the last 1024 bytes, no NUL-only or all-text content. This is checked on the staged file in the job's private directory.
   - **Tier 2, structural probe.** A small module `core/ingest/_probe.py` is run as a separate Python process (`python -I -m core.ingest._probe`; the staged file is opened by its fixed hash-derived name inside the job directory, so no argument carries client-identifying text). The probe uses the chosen PDF reader in strict mode to read the cross-reference data, the page tree, the encryption dictionary and the objects needed for the active-content scan (Q9). **It decodes only cross-reference streams and object streams** (typed `/XRef` and `/ObjStm`), because a compressed PDF cannot be read at all otherwise (F15, F16). It never decodes page content streams, image XObjects, fonts, XFA packets, embedded files or ICC profiles. It returns one small JSON object (version, encrypted flag, encryption label, page count, flags) on stdout, read through a bounded loop (4 KiB).
   - **How each limit is enforced.** A limit is called *enforced* only if the row names a mechanism that this design specifies and a test that pins it. Everything else is labelled best effort and the `IngestLimits` field documents that.

     | Limit | Mechanism | Class | Enforced? | Named test |
     |---|---|---|---|---|
     | `max_bytes` | our streaming loop counts bytes while writing and aborts at the cap; the declared length is never trusted | pre-parser, our code | yes | `test_limit_stops_endless_stream` |
     | zero bytes, `%PDF-` header, `%%EOF` tail | our code on the staged file | pre-parser, our code | yes | Tier 1 tests |
     | trailer `/Size` against `max_objects` | bounded regex on the last 64 KiB | pre-parser | **best effort** (the value can lie; xref-stream and hybrid files differ) | `test_lying_size_is_only_a_prefilter` documents that a lying value passes this step and is caught later |
     | strict parsing, no recovery | `PdfReader(strict=True)`; any `PdfReadError`, and any pypdf log record at WARNING or above captured by a handler on the pypdf logger, is a rejection (`InspectionIncomplete`). F17: non-strict mode silently rebuilds a broken xref | parser-level (library mode) plus our wrapper | yes at the pinned version | `test_broken_startxref_is_rejected`, `test_warning_log_is_a_rejection` |
     | `max_objects` | after the reader is constructed and BEFORE any object is resolved, count the in-use entries of `reader.xref` and `reader.xref_objStm`; reject above the limit; the later all-object scan also stops at the limit | our code over library data | **partly**: it bounds the scan, but reader construction itself (cross-reference chain, `/Prev` loops, xref-stream decode) is bounded only by the OS rows below | `test_object_count_over_limit_rejected` |
     | decoded size of a structural stream | the library's per-filter output cap (pypdf `ZLIB_MAX_OUTPUT_LENGTH`, 75 000 000 bytes at 6.17.0) raises `LimitReachedError`, mapped to `InspectionIncomplete`; the probe MAY lower the constant for its own process only (reviewer to confirm acceptable, otherwise the library default plus the memory row applies); any filter other than Flate (with predictor) on an `/XRef` or `/ObjStm` stream is rejected | parser-level, version-specific | yes at the pinned version; **re-test on every upgrade** | `test_flate_bomb_in_objstm_rejected` |
     | `max_depth`, direct-object nesting | the probe lowers `sys.setrecursionlimit`; `RecursionError` or `PdfReadError` is a rejection (F17: observed at one depth) | parser-level through the interpreter limit | yes for the tested depths only; native stack use per level varies by Python version | `test_nesting_depth_matrix` at several depths, on 3.11 and 3.13 |
     | `max_depth` and `max_pages`, page tree | our own iterative traversal with an explicit depth counter and a visited set (no recursion); stop at `max_pages + 1`; the declared `/Count` must equal the traversed count | our code | yes | `test_page_tree_loop_and_depth`, `test_count_mismatch_rejected` |
     | wall-clock time | the parent kills the child at `probe_timeout_s` (POSIX: `start_new_session` and kill the process group; Windows: `Popen.kill`) | OS process control | yes on both, killing is not cooperative | `test_probe_timeout_kills_child` (sleeping child; child must be gone) |
     | CPU time | `RLIMIT_CPU` in the child | OS, POSIX only | defence in depth, not relied on | none required |
     | memory | `RLIMIT_AS` set in the child before the reader is imported | OS, Linux only | **Linux only**: an allocation beyond the limit fails and the child is rejected; not reliable on macOS; **not enforced on Windows in T-008** | `test_memory_bomb_rejected_on_linux` (skipped with an explicit reason elsewhere) |
     | probe output size and shape | parent reads at most 4 KiB, kills on excess, validates exact keys and types | our code | yes | `test_probe_output_schema` |

     Only the rows marked "yes" are security guarantees. The Windows memory limit, the `/Size` prefilter and construction-time object counting are best effort and are listed as limitations in §10.
   - The reader is behind a small protocol (`PdfProbe`) with the pypdf adapter following MS §4.3 (adapter boundary; imports may stay lazy). `pypdf` is a core dependency (OD-3), so a missing reader means a broken install: ingestion then fails closed with a typed `PdfReaderUnavailable` and never skips validation.
3. **Alternatives.** (a) In-process pypdf: simpler, but a parser hang or memory blow-up takes the worker or dashboard down and cannot be killed from Python. (b) Raw-byte heuristics only (regex `/Encrypt`, `/Count`): no dependency, but trivially fooled by a hostile file, so it would give false confidence for an R3 task. (c) `pypdfium2` (native PDFium, BSD-3-Clause/Apache-2.0 per metadata) or `pikepdf` (MPL-2.0 per metadata, native QPDF): faster and more complete, but native code parsing hostile input is a larger memory-safety attack surface and licence terms need closer review. (d) `pdfminer.six` (MIT per metadata): extraction-oriented, pulls in `cryptography`.
4. **Security.** Process separation contains hangs, crashes and exceptions of the reader, and, on Linux, memory exhaustion (Q2a lists exactly what is and is not provided). The probe is NOT a sandbox: it has no network isolation, no filesystem isolation and no privilege reduction. It receives no document text from the parent, and it returns only fixed-shape facts. A pure-Python reader is less likely to suffer memory corruption but can still be slow, recurse deeply or decode a bomb, and a vulnerability in it would run with the owner's privileges (Q2a); the table above states which resource limits are enforced and which are not. The page limit for an encrypted file is checked after successful authentication (F14); until then only the byte-level size limit applies.
5. **Compatibility.** `subprocess` with a list argument (no shell) works on Windows. `resource` is POSIX only and `RLIMIT_AS` is reliable on Linux only, so Windows gets timeout-only containment in T-008 and macOS is unsupported for the memory limit (stated, not hidden). `python -I` isolates the child from the user's site directory and environment.
6. **Dependencies / migration.** Needs a PDF reader: recommended `pypdf` (already pinned at 6.17.0 in the `eval` extra; package metadata reports BSD-3-Clause; pure Python; no required native dependency). Adopting it for core use is a dependency change that needs the AGENTS.md rule 13 record (version, licence text read by the owner, hash) and a decision whether it becomes a core dependency or an optional `ingest` extra. This does not settle O-07: pypdf stays one of the T-009 candidates. No migration.
7. **Tests.** Tier 1: non-PDF renamed `.pdf`, text file, truncated header, missing `%%EOF`, leading garbage within and beyond 1024 bytes. Tier 2: the named tests of the enforcement table, with hostile fixtures built by a stdlib-only builder (`tests/support/hostile_pdf.py`; the `pikepdf` used for the exploration is not a dependency and is not used), asserting typed errors and that the child process is gone. A fake probe verifies the parent logic without any PDF library; a missing-library test proves fail-closed. A spy test wraps `pypdf.generic.EncodedStreamObject.get_data` and asserts that probing a compressed fixture decodes only `/XRef` and `/ObjStm` streams (it hooks a library internal, so an upgrade that moves it fails loudly and forces a review).
8. **Owner decision.** OD-2 (a separate probe process with timeout kill, the Linux-only memory limit, Windows timeout-only containment and NO sandbox or network isolation) and OD-3 (which reader and whether core or optional; disposition: `pypdf`, core).

### Q2a. What the separate probe process guarantees, and what it does not (added after review)

The probe is a separate OS process. That is **process separation**, not a sandbox. This table is the complete list of claims; anything not marked "provided" is NOT claimed.

| Property | Provided? | Mechanism and limits |
|---|---|---|
| Separate address space and interpreter | **Provided** | `subprocess` starts `python -I -m core.ingest._probe`. A hang, an unhandled exception or a crash of the reader does not take down the dashboard or worker; any abnormal exit, signal, non-JSON output or wrong schema is a rejection (Q2 table). |
| Environment hygiene | **Provided, as hygiene only** | `-I` (ignore `PYTHON*` variables, the user site directory and the working directory on `sys.path`), a minimal explicit environment (no inherited variables; on Windows only the few the interpreter needs), `close_fds`, stdin and stdout pipes only, stderr discarded, working directory an empty directory. This stops code injected through the environment and leaks to logs; it is not a security boundary. |
| Timeout termination | **Provided** | The parent kills the child at `probe_timeout_s`: on POSIX the whole process group (`start_new_session`), on Windows `Popen.kill` (terminates the direct process only; no Windows Job Object is used, so descendants would not be tracked; the probe spawns none, asserted by a static test). If the parent itself dies, the child is orphaned: best effort, the child arms its own deadline (POSIX `signal.alarm`, Windows a timer thread that exits the process). The parent-kill is tested on Linux; the self-deadline is defence in depth. |
| Memory restriction | **Linux only** | `RLIMIT_AS` set in the child before the reader is imported: a cap on that process's virtual address space, so allocations beyond it fail inside the child. It is not a cgroup limit, covers no disk use and no other processes, is not reliable on macOS and does not exist on Windows in T-008. |
| CPU-time restriction | **POSIX only, defence in depth** | `RLIMIT_CPU`; the wall-clock kill is the control relied on. |
| File-write restriction | **Optional, Linux only** | `RLIMIT_FSIZE = 0` makes writes to regular files fail. It does not stop reads, deletes, renames, writes to pipes or any network use, so it is not isolation. Claimed only if `test_probe_cannot_write_files_linux` exists and passes; otherwise not claimed. |
| Filesystem isolation | **NOT provided** | The child runs as the same OS user with the same permissions. It can read and write whatever the owner can: the database, the audit log, other clients' job directories and the inbox. |
| Network isolation | **NOT provided** | Nothing prevents the child from opening a socket. "The probe has no network code" means that OUR module imports no networking module (checked by a static import test, hygiene only) and that the reader is not intended to connect anywhere. It is not an enforced restriction, and T-008 does not claim it. |
| Privilege reduction or OS sandbox (seccomp, namespaces, containers, a restricted token or AppContainer, Job Objects with limits, the macOS sandbox) | **NOT provided, NOT proposed** | Not implemented, not enforceable by the standard library alone, and platform-specific. It would be a separate, scoped hardening task with its own tool and dependency review (candidate for T-020 or T-031 if the owner wants it). |
| Confinement of the password | **NOT provided** | The child holds the password in memory during the probe, received on stdin. A compromised child could read it. |

**Consequence.** The benefit is availability containment (hangs, crashes, runaway memory on Linux) and keeping parse failures away from the parent. It is not confidentiality containment: if an attacker reached code execution inside the probe, for example through a vulnerability or a malicious package in the reader's supply chain, that code would run with the owner's privileges and could read any workspace file, including other clients' documents, and use the network. Mitigations that exist: a pure-Python reader (no native code parsing hostile input), an exact pinned version with a recorded hash, a minimal dependency set, a review on every upgrade, and running on an owner-controlled machine. The residual is accepted only if the owner decides OD-2 accordingly.

**Tests.** `test_probe_runs_in_separate_process` (different pid); `test_probe_environment_is_minimal` (an inherited canary variable is absent); `test_probe_stderr_is_discarded`; the timeout, memory and output tests of the Q2 table; a static test that the probe module and `core/ingest` import no networking module and spawn no process (hygiene, labelled as such); a limitation-pinning test that the child CAN read a file outside the job directory (it documents that no filesystem isolation exists; a later sandbox task would change it deliberately); the optional `test_probe_cannot_write_files_linux`.

### Q3. Encrypted PDFs and the wrong-password criterion

1. **Issue.** "Wrong passwords are rejected" needs a library that can authenticate. T-007 fixtures are RC4-128 only. AES schemes are common in practice but are not covered by any fixture.
2. **Recommendation.** The probe reports an `encryption` label (`none`, `rc4-40`, `rc4-128`, `aes-128`, `aes-256`, `unsupported`) and authenticates when a password is supplied. Encrypted and no password: typed `PasswordRequired`. Wrong password: typed `WrongPassword` (one generic message, no hint whether a password exists). Unsupported scheme or missing decryption dependency: typed `UnsupportedEncryption` (never "treat as unencrypted"). A decrypted copy is NEVER written to disk: the staged file is always the original bytes. Add synthetic RC4-128, AES-128 and AES-256 fixtures (extend the T-007 generator or a T-008 fixture helper under `eval/`; password is a documented synthetic string; no real data).
3. **Alternatives.** Support RC4 and AES-128 only and reject AES-256 (F13 showed these decrypt without `cryptography`): fewer dependencies, but a document protected with AES-256 would be rejected and the user would see a failure for a legitimate file. Strip encryption on ingest and store a decrypted copy: rejected (stores an unprotected client document and weakens the "password only in memory" rule).
4. **Security.** Authentication result is never logged with the password. Error text is fixed. The audit event for an accepted encrypted file records only a hashed label of the scheme, never the password or a password-derived value (the audit schema also forbids such names, F2). No password hash is stored anywhere: a stored hash of a low-entropy password would make offline guessing trivial.
5. **Compatibility.** `cryptography` ships platform wheels; its licence per installed metadata is "Apache-2.0 OR BSD-3-Clause"; it needs `cffi`. Wheel availability for the target Windows Python must be checked at adoption (T-020). Pure-Python fallbacks cover RC4 and AES-128 (F13) only if the owner later withdraws the decision to adopt it.
6. **Dependencies / migration.** `cryptography` is recorded (OD-4 disposition) as a **core** dependency, a new pinned dependency NOT yet adopted: its licence text, version, hash, `cffi` dependency and Windows wheel availability must be reviewed and recorded in docs/MODELS.md first. No migration; `job_inputs` stores only the scheme label.
7. **Tests.** For each of RC4-128, AES-128, AES-256: correct password accepted; wrong password rejected; no password rejected; page count read after authentication. The AES-256 cases run against the real, installed `cryptography` and are not skipped. A separate test simulates an import failure of `cryptography` only to prove the fail-closed path: AES-256 then gives `UnsupportedEncryption` (not a crash, not "accepted"). Artefact scan after a password job: database, audit log, log output, staged files, subprocess arguments, environment and exception strings contain no password canary.
8. **Owner decision.** OD-4: adopt `cryptography` for AES-256 (recommended) or limit support to the pure-Python schemes and document the rejection.

### Q4. How ingestion records a job's input

1. **Issue.** The T-006A store has no input table and no public API that stores more than a state transition (F5, F7). The design record says T-008 "records a job's input, hashes and workspace layout and emits audit events through the T-006A store and writer", but that API does not exist. Audit events cannot hold a size or page count (F1) and must not use a `job.` prefix without extending the store (F3).
2. **Recommendation, Option A (atomic).** Add migration version 2 with table `job_inputs` (§6) and a store method `JobStore.ingest_job(job_id, record, *, key, actor)` that performs the CREATED to INGESTED transition and inserts the `job_inputs` row inside the same Phase 2 transaction as the audit-first writer. The audit event for that transition gains one extra hash `inp` = the record's commitment (a domain-separated SHA-256 over `input_sha256`, size, page count, encrypted flag, scheme label, sensitivity and layout version). The row is therefore authorised by the audit chain exactly as every T-006A row is: `_check_row_against_audit` is extended to expect `inp` when a `job_inputs` row exists and to recompute and compare the commitment, and `_verify_store_integrity` and `reconcile` gain the same check. Crash behaviour is inherited from T-006A (audit-first, pending row, positive-evidence reconcile) with no new protocol.
   - This modifies R3-reviewed `core/job_store.py` and the exact-key validation (F4). The change is small and local but is a change to proven code, so T-008 would need an independent R3 review of that delta in addition to the review of the new modules. The PR must keep the T-006A tests unchanged and green and add tests for the new branch.
   - `advance_stage(Stage.INGEST)` keeps working for the dummy pipeline. To avoid an INGESTED job with no input in production, T-009 (and any real worker) must call `store.get_input(job_id)` and fail closed if it is missing or does not verify (see §5.4). Whether to also make `advance_stage(Stage.INGEST)` refuse once a `job_inputs` row is required is OD-5b.
3. **Alternatives.**
   - **Option B (separate events).** Write an `ingest.recorded` audit event and a `job_inputs` row in their own small audit-first transaction, then call the unchanged `advance_stage(INGEST)`. No edit to the store, but it needs its own pending-op and reconcile logic (the hardest part of T-006A) duplicated, and a crash between the two leaves an input recorded for a job still in CREATED (harmless but another state to reason about).
   - **Option C (audit-only, no table).** The input commitment hash lives in an `ingest.recorded` event; size, page count and flags are not stored. Smallest, but later tasks (T-009 page routing, T-013 verification) need the facts, and without a table they would have to re-derive them by re-parsing.
   - **Sidecar JSON in the job directory.** A third consistency domain with no transactional link to SQLite or the audit log; rejected.
4. **Security.** The commitment makes `job_inputs` tamper-evident: editing the row without a matching audit event fails closed, the same property T-006A proved for transitions. The raw file name is not in the commitment (Q6). Option A keeps the single trust boundary the owner already accepted (the audit log).
5. **Compatibility.** SQLite and stdlib only; no platform difference.
6. **Dependencies / migration.** One new migration, `version = 2` unless another task has taken it first (the registry rule: a PR takes the next free version when it is prepared; T-032 and T-006B may also want one, and the merge-order rule in design record T-006 §3.3 applies). Version 1 is never edited. No new package.
7. **Tests.** Atomicity at every T-006A fault point (`after_phase1`, `after_audit_append`, `before_commit`, `after_commit`, `after_confirm_append`): either both the transition and the input row exist or neither. Replay of the same key creates no second row or event. A conflicting replay (different input, same key) is refused. Tampering tests: edit `job_inputs.size_bytes` or delete the row, and writers and reads fail closed with `JobStoreCorruptError`; delete the input event hash key and the same. All existing T-006A tests unchanged and green. Migration test: applies from empty, applies on a version 1 database, hash recorded, idempotent.
8. **Owner decision.** OD-5: choose Option A, B or C; OD-5b: whether `advance_stage(Stage.INGEST)` stays available outside tests.

### Q5. Where the sensitivity class is stored

1. **Issue.** Ingestion must classify input as CLIENT_CONFIDENTIAL, but no table holds a class (F9).
2. **Recommendation.** `job_inputs.sensitivity TEXT NOT NULL CHECK (sensitivity = 'client_confidential')` in this task, using the value of `core.policy.Sensitivity.CLIENT_CONFIDENTIAL`; it is part of the commitment hash. T-008 never changes it, never downgrades it, and offers no way to pass another class. The policy gate (T-017 and later) reads the class from the verified `InputView`.
3. **Alternatives.** A `sensitivity` column on `jobs` (touches a T-006A table and its replay validation); an in-memory default (not persisted, so a later task could forget it); allowing PUBLIC for synthetic fixtures (useful for tests but a footgun).
4. **Security.** A hard-coded single allowed value means a bug or a caller cannot ingest a client file as PUBLIC. Synthetic test jobs are also classified CLIENT_CONFIDENTIAL, which is the safe direction.
5. **Compatibility.** None.
6. **Dependencies / migration.** Part of the version 2 migration. When a later task needs another class (for example INTERNAL documents), it adds a new migration relaxing the check.
7. **Tests.** The CHECK constraint rejects other values in a direct SQL insert; a tampered value fails the commitment check; the API has no sensitivity parameter.
8. **Owner decision.** OD-6: confirm "always CLIENT_CONFIDENTIAL for now, in `job_inputs`".

### Q6. Filename policy and Windows path rules

1. **Issue.** The guide says "safe filename normalisation" and "no filename if it could identify a client", but does not say whether an original name is kept.
2. **Recommendation.** Store no original filename anywhere: not in the database, audit log, logs, exception messages or the directory tree. The staged file is `jobs/<job_id>/input/<sha256>.pdf` (lowercase hex). If a caller supplies a display name, `validate_upload_name(name)` checks it and raises on: path separators (`/`, `\`), `..`, NUL and control characters, drive prefixes (`C:`), UNC prefixes, alternate data stream syntax (`name:stream`), leading or trailing space or dot, Windows reserved device names with or without an extension (CON, PRN, AUX, NUL, COM1 to COM9, LPT1 to LPT9, case-insensitive), names over 255 characters, and an extension other than `.pdf` (case-insensitive). Validation uses Unicode NFC first and rejects, never silently "cleans", the name. The name is then discarded. The UI (T-014) may keep a human label in the browser session only; persisting a label is a later owner decision.
3. **Alternatives.** Store a user-entered job label (the owner decides what to type; risk: a CA types a client name); store a salted hash of the name (useless for display, adds a guessable record).
4. **Security.** Removes a whole class of leakage and traversal bugs because no caller-controlled string reaches the filesystem. Reserved names and ADS are rejected even though the name is not used, because the guide's acceptance criterion requires "path traversal names" to be rejected explicitly and a future change might reuse the name.
5. **Compatibility.** Generated names are ASCII hex and job ids are 32 ASCII characters, so the layout is valid on NTFS and ext4. Path length: root plus `jobs/<32>/input/<64>.pdf` must fit the Windows limit; a root longer than a configurable bound (proposed 150 characters) is rejected at start rather than failing later. Antivirus or indexers can briefly lock a freshly written file on Windows; `os.replace` may raise `PermissionError`, which is surfaced as a typed storage error without silent retry loops (a bounded retry count may be added; behaviour to be validated in T-020).
6. **Dependencies / migration.** None.
7. **Tests.** A table of hostile names (each rejected with a typed error and none touching the filesystem); a name that is valid but identifying (`Acme Traders FY24.pdf`) is accepted for validation and then provably absent from the database, audit log, directory listing and exception text; reserved-name matrix.
8. **Owner decision.** OD-7: confirm "no original filename persisted".

### Q7. Workspace root, layout, file mode, and the path guard

1. **Issue.** No workspace root configuration or job directory layout exists, and `guard_db_path` (F8) cannot serve job directories.
2. **Recommendation.** `IngestConfig.workspace_root` is a required `Path` (no default and no environment fallback). It must already exist, be a real directory (not a symlink, junction or reparse point), and must be the same workspace passed to `JobStore`. Layout:
   ```
   <workspace>/                      # owner-private
     jobs.db, jobs.db-wal, -shm      # T-006A (path chosen by the caller, guarded by guard_db_path)
     audit.jsonl                     # T-004
     inbox/<id>.upload               # optional parking for received uploads (Q8), opaque ids only
     jobs/<job_id>/
       input/<sha256>.pdf            # immutable staged original, content-addressed
       scratch/<random>.part         # in-progress copies only; removed by T-008 on error paths it reaches; crash orphans stay until a later purge task
   ```
   POSIX modes: directories 0700, files 0600 (`os.fchmod` after creation, as T-006A does for the database). A new module `core/ingest/paths.py` provides `guard_workspace_path(workspace, *parts)`: every component is checked with `lstat` (no symlink, regular directory or file), the result must remain under the resolved workspace, `..` and absolute parts are refused, and on POSIX operations use `dir_fd` with `O_NOFOLLOW` so the check and use are one step. On Windows the check rejects reparse points through `st_file_attributes`. `guard_db_path` and all T-006A code stay untouched.
3. **Alternatives.** Refactor `guard_db_path` into one shared helper (less duplication, but edits R3-reviewed code for no functional gain); a configurable layout (more flexibility, more attack surface); keep the staged file under its source path (arbitrary filesystem access, rejected).
4. **Security.** All paths are built from the workspace root plus fixed segments, a validated job id and a hex digest; no caller string forms a path. No arbitrary filesystem access. The check-then-use race is narrowed with `dir_fd`/`O_NOFOLLOW` on POSIX and remains best effort on Windows (same residual as T-006A, stated). The root must not be inside a synced folder or the Git repository: the guard refuses a root that contains a `.git` entry on any ancestor, and the owner is responsible for sync folders (MS §5).
5. **Compatibility.** `os.replace` is atomic on both platforms for same-volume paths; the scratch and input directories share a volume by construction. Directory `fsync` exists on POSIX only; on Windows the durability of the rename is the file system's (stated residual). Case-insensitive file systems cannot collide because names are lowercase hex.
6. **Dependencies / migration.** None.
7. **Tests.** Root missing, root a symlink, root inside a repo; `..` and absolute parts; symlinked `jobs`, `jobs/<id>`, `input`; a file where a directory is expected; hard-linked staged file; modes 0700/0600 (POSIX); a swap-during-open test like T-006A's.
8. **Owner decision.** OD-8: approve the layout, the modes, and "new guard, `guard_db_path` untouched".

### Q8. Ingest interface and the T-006A callback boundary

1. **Issue.** T-006A's callback must be side-effect-free and repeatable (F6) and copy-in writes a file. The interface (path versus stream) and the crash order between the copy and the INGESTED transition are unspecified.
2. **Recommendation.**
   - **Interface.** `ingest_pdf(store, job_id, source: BinaryIO, *, config, password=None, upload_name=None, actor="worker")` takes a binary stream. No function of `core/ingest` takes a filesystem path, a relative path or a file name as a location. The only path in the API is `IngestConfig.workspace_root`, trusted configuration validated once at construction (it exists, is a real directory and is not a symlink), never per-request input.
   - **Inbox by opaque identifier (resolves the earlier conflict).** An upload handler (dashboard, later Telegram) that needs to park a received file uses three functions in `core/ingest/inbox.py` (plus two read-only ones, `inbox_list` and `inbox_report`, described in Q8a): `inbox_save(config, source) -> InboxId` writes `<workspace>/inbox/<id>.part` (created exclusively, 0600), enforces the size cap while streaming, fsyncs and renames to `<id>.upload`; `inbox_open(config, inbox_id) -> BinaryIO` returns a read-only stream; `inbox_discard(config, inbox_id) -> bool` removes the file or files of that one id and nothing else. **Contract:** (1) the id is validated first (a malformed id raises `InvalidInboxId` before any filesystem call). (2) It removes whichever of `<id>.upload` and `<id>.part` exist: normally exactly one (`.upload` after a completed save, `.part` after an interrupted one); if an anomalous state has both for the same id, both are removed, since both belong to that id. (3) Each name is built from the validated id and a fixed extension under `workspace_root/inbox/`; there is no glob, no directory listing, no prefix or age matching, so a file of another `InboxId` (including an id differing by one character) cannot be selected. (4) Each target is unlinked without following symlinks and must be a regular file; a symlink or other non-regular entry at that name is refused with `IngestStorageError` and its target is untouched. (5) It never looks at file age and deletes nothing merely because it is old. (6) If neither file exists it is an **idempotent no-op that returns `False`** (it returns `True` if at least one file was removed); it does not raise. This is the single contract used everywhere in this document: the retry after a crash during a discard ends in the same wanted state, and a never-existing but well-formed id cannot be told from an already discarded one (the caller can use `inbox_list`). By contrast `inbox_open` needs a file, so an id with no completed `<id>.upload` (missing, or only a `.part`) raises `InboxNotFound`. An `InboxId` is a `str` subtype created only by `inbox_save` from `secrets.token_hex(16)`: exactly 32 lowercase hexadecimal characters, matched with `fullmatch` (so no separator, dot, uppercase, non-ASCII digit, NUL or other length), carrying no user-derived text. The path is always `workspace_root / "inbox" / f"{id}.upload"`, built by the code from a validated id and a fixed directory name, opened with the workspace guard and `O_NOFOLLOW`, and the opened file must be a regular file with one link. A name such as `../x`, an absolute path or a client file name is not an `InboxId` and is rejected with `InvalidInboxId` before any filesystem call. Deleting inbox files is never automatic: the caller decides when to call `inbox_discard` (OD-16). Capacity limits, crash consequences and abandoned-upload identification are in Q8a (OD-17).
   - **Order (§7).** Stream to `scratch/<random>.part`, hashing and counting while writing, enforce the size cap while streaming, fsync; re-read and re-hash the part file and compare; run Tier 1 and Tier 2; atomically publish to `input/<sha256>.pdf` (content-addressed: if the destination already exists with the same hash the part is discarded); then ONE call `store.ingest_job(...)`. There is no step after the commit that changes anything external, so no outbox and no post-commit hook is needed.
   - **Why this respects T-006A.** The preparation (steps up to publish) is repeatable: the same bytes produce the same path, so repeating is a no-op. It has no externally visible effect: the job directory is private and the file is not referenced by any state until the commit. The transition itself stays audit-first and at-most-once (the idempotency key is derived from the job id and the input hash). The T-006A contract wording says the callback "must not write files outside scratch space"; the staged input lives inside the job's own private directory, so this design treats `jobs/<job_id>/` as the job's scratch tree. That interpretation is an explicit owner decision (OD-9). If the owner rejects it, the alternative is to stage only in `scratch/` and perform the content-addressed publish as an owner-approved outbox step, which needs a separate scoping task first (T-006A handoff).
   - **Pipeline integration.** The ingest function performs the INGEST transition itself, so a pipeline run that starts afterwards begins at EXTRACT. `run_pipeline` and `prepare_stage` are unchanged; T-008 never passes file handles through the callback (the callback receives only a `Stage`, F6).
3. **Alternatives.** Path-based API (arbitrary filesystem access; rejected); outbox (correct for post-commit effects, but the ingest effect must precede the commit, so an outbox adds machinery without benefit); copy after commit (a committed INGESTED job could have no file after a crash; unacceptable).
4. **Security.** Validation fails closed before any state change: a rejected input leaves the job in CREATED with no input row (the caller may retry or cancel). Disk-full and I/O errors raise `IngestStorageError`, remove the part file on a best-effort basis, and never produce a partial committed state. Typed errors never contain the file name, content or password.
5. **Compatibility.** Stream reads with a fixed chunk size behave the same on Windows; text-mode pitfalls are avoided by `BinaryIO` only.
6. **Dependencies / migration.** Uses Q4's migration and API.
7. **Tests.** Crash-injection at each step (§7); orphan part files and orphan published files leave the job usable and a retry succeeds; a repeated call with the same bytes is idempotent; a second call with different bytes on an already INGESTED job is refused; no function accepts a path (the signature test of acceptance criterion 9, which also covers `InboxId` and `inbox_open`); the callback receives no file handle; the T-006A callback tests still pass.
8. **Owner decision.** OD-9: confirm that the job's private directory counts as scratch space for staging, or require an outbox first.

### Q8a. Inbox resource and retention policy (added after review)

1. **Issue.** An inbox file lives until the caller calls `inbox_discard`. Nothing bounds how many files or bytes accumulate, nothing says what happens when the process crashes before the discard, and nothing identifies abandoned files.
2. **Consequences of a crash before discard (no inbox state exists in the database; the inbox is files only).**

   | Crash point | What remains | Consequence |
   |---|---|---|
   | during `inbox_save` | a `<id>.part` of unknown completeness (up to `max_bytes`) | never usable; invisible to the user; disk space and a client fragment retained; **the inbox may now be above its configured limit** (see the enforcement notes below) |
   | after the rename, before the caller receives the id | a complete `<id>.upload` that nobody holds the id for | an orphan: a complete plaintext client file that no session can name |
   | caller crashed or restarted while holding the id | `<id>.upload` | the id is lost with the process memory; the file persists |
   | after a successful ingest, before `inbox_discard` | `<id>.upload` AND the staged `jobs/<job_id>/input/<sha256>.pdf` | two plaintext copies; the inbox copy is redundant |
   | during `inbox_discard` | each file of the id is either present or gone (one unlink per file) | no partial file state; calling `inbox_discard` again removes what remains or is a no-op |

   Without further design, these files accumulate silently: a growing privacy exposure (plaintext client documents at rest outside any job, possibly captured by a backup) and a disk-exhaustion risk.
3. **Recommendation: owner-selectable limits and identification, no automatic deletion.**
   - `InboxPolicy` is a required, frozen field of `IngestConfig` with no hidden defaults (the owner chooses the values; the figures below are proposals, not measurements): `max_total_bytes` (proposal 1 GiB), `max_pending` (proposal 20 files), `on_full` (the only value in T-008 is `REJECT_NEW`), `abandoned_after` (proposal 7 days) and `partial_after` (proposal 1 hour). Hard ceilings in code that configuration cannot exceed (proposal 20 GiB and 1000 files); zero or negative values are rejected.
   - **Capacity reached:** `inbox_save` raises `InboxFull` before keeping the new file. Nothing is evicted and nothing is deleted. The caller reports the condition to the owner, who frees space with `inbox_discard`. Both `.part` and `.upload` files count toward both limits.
   - **Enforcement: what is strict and what is not.** The ceilings and the policy values are different things from what the disk actually holds.

     | Item | Kind | Strictness |
     |---|---|---|
     | Hard ceilings on the configured values (proposal 20 GiB, 1000 files) and rejection of zero or negative values | configuration validation at construction | strict, but it limits what the owner may CONFIGURE, not what is stored |
     | Per-upload size `max_bytes` (Q1) | enforced while streaming | strict per file, including for a `.part` file left by a crash |
     | `max_pending` and `max_total_bytes` | admission control by directory scan | **NOT a strict runtime storage guarantee**; best effort, described below |

   - **How admission works.** Before writing, `inbox_save` scans the inbox. Every `.part` and every `.upload` file counts toward both limits. If the count is already at `max_pending`, or the byte total is already at or above `max_total_bytes`, it raises `InboxFull` and writes nothing. This is how a limit that was exceeded earlier (see the next point) keeps rejecting new uploads: subsequent saves count the leftover `.part` and `.upload` files and refuse until the owner frees space with `inbox_discard`. The size of an upload in progress is unknown when the scan runs, so after the new file is complete `inbox_save` scans again and, if the total now exceeds a limit, removes ITS OWN just-written file and raises `InboxFull`.
   - **A crash during `inbox_save` can leave the inbox above its configured limit.** If the process dies after bytes have been written but before that second scan (or before the rename), the `.part` file stays, up to `max_bytes` in size, and nothing removes it: the post-write check never ran, and T-008 deletes nothing automatically. The aggregate can therefore be above `max_total_bytes` (or the count above `max_pending`) with no error having been reported to anyone. The leftover is listed by `inbox_list`, classified `partial` once older than `partial_after`, and removed only when the owner explicitly calls `inbox_discard` for its id (`inbox_discard` removes whichever of `<id>.part` and `<id>.upload` exists for that id, per the contract in Q8; this adds no automatic deletion). Until then the exceeded limit stays visible to every later save, which is rejected.
   - **Concurrent writers.** Two writers in separate processes can both pass the first scan, because the scan and the write are not atomic. Each then adds up to `max_bytes` (and one file). The post-write scan makes a writer withdraw its own file when it sees the total over the limit, so it usually brings the inbox back within the limit, but it does so after the fact, it may reject both writers (a fail-closed outcome), and it does not run at all for a writer that crashes.
   - **Bound, stated honestly.** The aggregate can exceed `max_total_bytes` by at most the bytes of the writers that passed the admission scan before the total crossed the limit and were not withdrawn, at most `max_bytes` each, and by one file each for `max_pending`. T-008 does not bound how many such writers exist: that depends on the callers (one dashboard session serialising its uploads is a caller-side mitigation, not a T-008 guarantee). In a sequential run with no crash, the limit is not exceeded when a save returns. The post-write check is NOT claimed to be a hard aggregate limit under concurrent writers or process crashes.
   - **Residual risk and what strict enforcement would need.** The residual is a bounded-per-writer but unbounded-in-count overshoot of the owner's disk and privacy budget by interrupted or concurrent uploads, until the owner discards the leftovers. Strict enforcement would require a cross-process admission mechanism that T-008 does not contain: for example an OS-level file lock around the scan-and-reserve step (the lock facility is T-006B scope, D-043, and its library choice is undecided), or a reservation scheme (fixed slots created with `O_EXCL`, each reserving `max_bytes`) with its own rule for reclaiming slots left by crashed writers. Neither is designed or introduced here: no lock, no dependency and no automatic deletion are added. Whether strict enforcement is required, and so whether such a mechanism is a later task, is part of OD-17.
   - **Identification.** Two read-only functions that never delete: `inbox_list(config) -> InboxListing` returns, per file, only the `InboxId`, its size, its age (from the file modification time) and a state, so a restarted session can recover ids; `inbox_report(config, store) -> InboxReport` additionally hashes each complete upload and classifies it: `pending` (younger than `abandoned_after`), `abandoned` (older and not matching any recorded job input), `redundant` (its SHA-256 equals a verified `input_sha256` of an ingested job, so the data exists in the staged copy), `partial` (a `.part` older than `partial_after`). Names and content are never returned. Neither function takes an `AuditLog` or writes anything: **reports and listings are read-only and are not audited.**
   - **Scan bound (separate from `max_pending`).** `max_pending` and `max_total_bytes` are best-effort admission limits and can be exceeded by crashes and concurrent writers, so they cannot bound how many directory entries a scan meets. Every scan of `inbox/` is therefore bounded by its own fixed constant in code, `INBOX_SCAN_ENTRY_LIMIT` (fixed at 1 000 directory entries, not derived from measurement; not an owner setting). The scan reads entries lazily and stops after the limit plus one. Behaviour at the bound is explicit and fail closed: `inbox_save` raises `InboxFull` (reason: scan bound) and writes nothing; `inbox_list` and `inbox_report` return the first `INBOX_SCAN_ENTRY_LIMIT` entries sorted by `InboxId` with `truncated = True` (never a silent cut), so the owner can discard some ids and list again (there is no cursor or pagination in T-008). Directory entries that are not a well-formed `<id>.part` or `<id>.upload` (other files, directories, symlinks, malformed names) are counted toward the bound, never listed, never opened and never touched by any inbox function. They are not invisible: `InboxListing` and `InboxReport` carry `unrecognised_entries`, a bare count (at least that many; the count covers only the entries read before the bound stopped the scan) with no names, sizes or types, and `InboxFull` raised for the scan bound states the count in fixed text. When the scan bound is reached only because of such entries, the owner sees `entries` small and `unrecognised_entries` large, which identifies the cause. The inbox API has deliberately no function to remove them. **Recovery path (no filename is ever shown by T-008):** whoever administers the workspace host (not the application) inspects the `inbox/` directory with the host's own file tools, removes the entries that do not match `<32 lowercase hex>.upload` or `.part`, then lists again. A file that does match that pattern must NOT be deleted by hand: it is removed with `inbox_discard`, so that `inbox.discarded` is recorded. If an unrecognised entry is a client document, treat it as client-confidential data and handle it under the same retention rules. Which entries are read when the directory exceeds the bound depends on the file system's enumeration order, so a truncated result is sorted among the entries read, not globally. The bound is a resource guard, not a storage guarantee.
   - **Report byte budget.** The entry bound alone does not bound `inbox_report`'s work (1 000 files of up to `max_bytes` each is far too much to hash), so `inbox_report` has a second fixed constant, `INBOX_REPORT_MAX_BYTES` = 1 GiB (fixed in code, not an owner setting, not measured). It processes the entries in `InboxId` order and keeps a running total of the sizes of the complete uploads it has hashed. **Before hashing a file it checks whether adding that file's size would exceed the budget; if so it stops, without reading the file.** (`.part` files are classified by age only, are never hashed and cost no budget.) A stop for either bound sets `truncated = True` on the report and records the reason (`scan_limit`, `byte_budget` or both) and how many listed entries were left unclassified. A truncated report is never presented as complete, and an entry that was not classified is never reported as `abandoned` or `redundant`. Any single upload fits the budget, because the per-file ceiling (250 MiB) is below it. The owner can discard files and run the report again; there is no cursor.
   - **Cleanup.** Only the existing explicit `inbox_discard`. T-008 adds NO automatic or scheduled deletion and no eviction. Whether any automatic cleanup is ever wanted (for example removing `redundant` files, or `abandoned` files after a stated period) is an unresolved owner decision, because discarding an `abandoned` file destroys the only copy of an upload the user may still want, and an age rule can misfire (clock changes, file timestamps). A bulk cleanup helper is **deferred** (OD-17c): T-008 contains none. If the owner later wants one, the recommended form is a separate, later task with a plan-then-apply pair (`inbox_report` produces a plan; applying it needs the explicit list of ids).
   - **Audit (OD-17b: audit saves and actual discards, with hashes only).** `inbox_save` appends `inbox.saved` and `inbox_discard` appends `inbox.discarded`; nothing else in the inbox is audited. Both events carry hashes only and no name: `inbox_ref` (SHA-256 of the `InboxId` text, so the two events can be matched without storing the id) and, for `inbox.saved`, `content` (the SHA-256 computed while streaming). `job_id` is `None` and the action names do not begin with `job.` (F3, so the store ignores them). `inbox.discarded` is appended only when a file was actually removed, never for the `False` no-op. `inbox_list` and `inbox_report` are read-only, take no `AuditLog` and are not audited. Ordering (proposal for the reviewer): the event is appended AFTER the rename (save) or the unlink (discard), so it never claims something that did not happen. **If the append of `inbox.saved` fails, `inbox_save` fails closed and tries to remove its own just-written `<id>.upload`; that cleanup is best effort, not guaranteed** (on Windows an antivirus scanner or an indexer can hold the file open and the unlink fails). Two typed outcomes, both with fixed error text that contains no id, path or name: (1) cleanup succeeded: `IngestStorageError`, nothing remains, no event exists; (2) cleanup also failed: the subclass `InboxSaveUnrecorded` (of `IngestStorageError`), meaning a complete upload may remain in the inbox that has **no `inbox.saved` event and whose id the caller never received**. The leftover is not lost to the owner: it counts toward `max_pending`, `max_total_bytes` and the scan bound like any file, appears in `inbox_list` and `inbox_report` as an ordinary entry (`pending`, later `abandoned` by age; it is typically the youngest entry, which the exception's timing identifies; this is an inference, since the design does not attach the id to the exception, to keep error text fixed), and is removed by the owner with `inbox_discard` on that id, which appends `inbox.discarded` with no matching `inbox.saved` (documented, expected). `inbox_report` does not read the audit log, so it cannot label such an entry as unrecorded. `inbox_discard` has already removed the file when its append fails: it raises `IngestStorageError`, and a retry returns `False` with no event (the discard is then unrecorded). **Residual:** a crash between the file operation and the append leaves a save or discard with no event, so these events are evidence, not a completeness guarantee. Each append verifies the whole chain, so volume matters (T12).
4. **Alternatives.** Automatic expiry by age (convenient, but silent data loss; not recommended without an explicit decision); evict-oldest when full (data loss at the worst moment); an `inbox` table in the job database (exact state and no directory scan, but couples the inbox to the migration and R3 store code and still cannot know what the user wants kept); no inbox at all, stream-only (OD-16 alternative: no retention problem inside T-008, but every caller then owns the handling of received files).
5. **Security, privacy and disk exhaustion.** The inbox holds client documents, possibly password-protected, outside any job; owner-only modes apply (Q7) but backups or synced folders can copy them (MS §5: keep workspaces out of synced folders). Leaving the inbox copy after ingestion doubles the at-rest copies; callers should discard after a successful ingest. Capacity limits turn unbounded growth into a typed, visible failure for later uploads, but they are best-effort admission control, not a strict bound (see the enforcement notes). A full disk is reported as `IngestStorageError`, and T-006A writes then fail closed. Residual: `jobs/` has no aggregate limit in T-008 (purge is a later task, Q11).
6. **Compatibility.** Directory scans are bounded by the separate fixed `INBOX_SCAN_ENTRY_LIMIT` (see the scan bound above), NOT by `max_pending`; `inbox_report` hashes complete uploads, and its work is bounded by `INBOX_REPORT_MAX_BYTES` (1 GiB), not by the entry bound times `max_bytes`. File modification times depend on the file system (resolution, clock changes) and are used only to label entries, never to delete. Windows rename and antivirus behaviour as Q6.
7. **Dependencies and migration.** None; no database table.
8. **Owner decision.** OD-17: the policy values and ceilings; `REJECT_NEW` as the only capacity behaviour; the `abandoned_after` and `partial_after` thresholds; whether T-008 may ever delete automatically (recommended: no); whether a plan-then-apply bulk helper is wanted (deferred); whether inbox saves and discards are audited (yes, hashes only). Dispositions are recorded in §11.

### Q9. Accepted file types and hostile-PDF handling

1. **Issue.** "PDF only?" and how to treat decompression bombs, active content, time limits and process handling are not specified.
2. **Recommendation.** T-008 accepts PDF only (workflow W1). Other types (images, XLSX, CSV for later workflows such as invoices) are added by the task that needs them through a type registry, not now.
   - **Correction to the first draft.** The first draft promised both active-content detection and "never decode streams". That is inconsistent for compressed PDFs: in the sample of F15 the action is invisible in the raw bytes, and `#xx` name escapes defeat a raw scan even without compression. The defensible mechanism is a structural scan, and a structural scan must decode the streams that carry the structure.
   - **Other typed rejections:** missing or malformed header or `%%EOF`; encrypted without a usable password; page or object limit exceeded; probe timeout; invalid upload name.
   - **What is decoded.** Only cross-reference streams and object streams (`/XRef`, `/ObjStm`), subject to the decoded-size cap and filter rule of the Q2 table. Everything else stays undecoded: page content streams, images, fonts, XFA packets, embedded files. Skipping content streams loses no active-content coverage because PDF actions, JavaScript, launch targets and attachments are dictionary objects (and the objects they reference), not graphics operators; the scripts themselves are never read, the presence of the key is the finding.
   - **What is inspected: an all-object scan.** After the cross-reference data is loaded and the object-count check has passed, the probe resolves every in-use object of the final cross-reference (not only the objects reachable from the catalog, so an unreferenced or orphaned action object is also found), decoding each containing object stream once, and examines every dictionary, including nested direct dictionaries and arrays up to the depth limit. Names are compared after the reader has normalised `#xx` escapes. The file is rejected (`ActiveContentRejected`) if any dictionary contains one of these keys or action types: `/JavaScript`, `/JS`, `/Launch`, `/SubmitForm`, `/ImportData`, `/GoToR`, `/GoToE`, `/Rendition`, `/Movie`, `/Sound`, `/Screen`, `/RichMedia`, `/RichMediaContent`, `/3D`, `/EmbeddedFile`, `/EmbeddedFiles`, `/EF`, `/FileAttachment`, `/XFA`, `/OpenAction`, `/AA`. Plain `/URI` link actions are allowed (they act only on a user click in a viewer). The list is a proposal for the reviewer and owner (OD-10); it is conservative and may reject a legitimate file that carries stray objects.
   - **When inspection is not conclusive, fail closed.** The result is `InspectionIncomplete` (never "assume clean") when: any object fails to parse or resolve; the reader had to recover or rebuild the cross-reference (strict mode, Q2 table); an `/XRef` or `/ObjStm` stream uses a filter other than Flate (with predictor), or its decoded size cap is hit; an object-stream `/Extends` chain loops or is deeper than the depth limit; the object count exceeds the limit; the file is encrypted and not authenticated, or the encryption is unsupported; the probe times out, runs out of memory or exits abnormally; the page tree is inconsistent (Q2 table); or the reader raises for any other reason.
   - **What this does not claim.** It does not detect malware in general. Exploits aimed at a viewer's image, font or parser code, malformed images and polyglot files are not active content in this sense. T-008 never renders or opens the document, and every later task keeps treating the staged file as hostile. Superseded revisions of an incrementally updated file are not inspected, only the effective final document (residual; a test pins the behaviour). Decoding page content, images and fonts is T-009's job and needs its own limits (note for T-009).
3. **Alternatives.** Accept everything and flag; accept images now (scope creep, wider attack surface); ignore active content (leaves a rejected-by-default control off).
4. **Security.** The probe runs as a separate process under the enforced limits of the Q2 table (time everywhere, memory on Linux only), is a separate process whose own code opens no connections (a property of our module, checked by a static import test, not an enforced restriction: see Q2a), and its output is schema-checked by the parent. Any unexpected output, non-zero exit or oversize output is a rejection, never a pass. Rejection of anything not conclusively inspected is the safe default; the owner may later allow a recorded warning for specific constructs.
5. **Compatibility.** As Q2.
6. **Dependencies / migration.** None beyond Q2.
7. **Tests.** All fixtures are built by the stdlib-only builder (`tests/support/hostile_pdf.py`, synthetic). Rejected: an `/OpenAction` with a JavaScript action inside a compressed object stream (the case a raw scan misses, F15); the same with a `#xx`-escaped name; `/EF`, `/XFA`, a `Launch` annotation and a page `/AA`; the same action placed in an unreferenced orphan object (all-object scan); an `/ObjStm` with an unsupported filter, a Flate bomb, an `/Extends` loop (`InspectionIncomplete`); a broken `startxref` (strict mode); a truncated xref; a probe returning garbage; a timeout (child gone). Accepted: a clean uncompressed PDF, a clean compressed PDF, a PDF containing a `/URI` link, a multi-revision file (only the final revision is inspected; pinned). The F16 spy test proves that only `/XRef` and `/ObjStm` streams are decoded. A negative control proves the raw scan alone misses the compressed sample (so the test would catch a regression to raw scanning).
8. **Owner decision.** OD-10: PDF only; reject rather than warn on active content.

### Q10. In-memory password interface

1. **Issue.** The interface, attempt limits, clearing, and what happens to a job whose password was lost (for example after a restart) are unspecified.
2. **Recommendation.** `PdfPassword` is an opaque object: stores the secret in a `bytearray`, `repr`/`str` return a fixed placeholder, pickling and copying raise, `clear()` overwrites the buffer and is called in a `finally` after use (best effort: Python `str` objects handed in by a caller cannot be wiped, MS §5 says "where feasible"). The probe receives the password on its standard input pipe (never in arguments, the environment, a temporary file, a log, an exception or an audit field) and closes the pipe immediately. `ingest_pdf` makes exactly ONE authentication attempt per call and keeps no attempt state.
   - **T-008 claims no password-attempt limit.** The first draft proposed five attempts per job held in memory. That counter is reset by a new session object or a process restart, and any caller able to call `ingest_pdf` can do either, so it is not a security control. Persisting it would survive restarts but would still not be effective: a caller can create a new job for the same file (a fresh counter), a persisted counter lets anyone who can reach the interface lock the legitimate user out, and, above all, the password check is a local computation on the file, so anyone holding the PDF bytes can guess offline with no counter at all, while someone without the bytes cannot reach the interface. Who may call the interface (dashboard on localhost, worker, later Telegram with an allowlist) is decided by T-014 and T-016, which own authentication and rate limiting. A "stop after five wrong tries" prompt is a usability feature for T-014, not a T-008 guarantee.
   - What T-008 does provide: stateless single attempts, a fixed error message that does not say whether a password exists, and, if OD-14 is accepted, an audited rejection event per failed attempt (durable evidence, not enforcement).
   - After ingestion T-008 does not keep the password. T-009 needs it again to read an encrypted statement; the owner chooses what happens when it is no longer in memory (OD-12): recommended, T-009 fails closed with `PasswordRequired` before consuming retry budget, and the user supplies it again; the alternative of marking the job FAILED uses a retry slot (the retry budget is 3, `MAX_RETRIES` in `core/state_machine.py`) and is worse for the user.
3. **Alternatives.** Store the password encrypted (violates "never persisted" and AGENTS.md rule); keep it in an OS keyring (persistence by another name; also a prompt-injection-adjacent target); pass it to the probe in an environment variable (visible to the process table and inherited); a persisted per-job or per-file-hash attempt counter (needs a column or table in the version 2 migration; survives restarts but has the bypass and lock-out problems above, so at most a labelled non-security speed bump); an in-memory counter (rejected as a security claim for the reason above).
4. **Security.** The audit schema already refuses password-like hash names (F2). Tests assert absence in every artefact (database, WAL, audit log, logs, staged and scratch files, subprocess arguments and environment, exception strings, `repr` of every object). A password typed into Telegram is itself a leakage channel; the T-016 task must treat that separately (note for T-016, not solved here).
5. **Compatibility.** Pipes work on Windows. Memory wiping is best effort on every platform.
6. **Dependencies / migration.** None.
7. **Tests.** Canary-password scan as above; `repr`, `str`, `pickle`, `copy` safety; `clear()` zeroes the buffer; statelessness: ten consecutive wrong-password calls each return `WrongPassword`, store no counter, change no job state and write no row; a new `IngestConfig` or process makes no difference; the probe command line is asserted password-free.
8. **Owner decision.** OD-11: confirm that T-008 makes one attempt per call and claims no attempt limit (or choose the optional persisted speed bump, labelled non-security). OD-12: the behaviour when the password is no longer in memory (recommended: re-prompt, no retry slot used).

### Q11. Retention and purge

1. **Issue.** MS §5 says files are retained until the owner purges them and a purge records what was deleted and when. No purge task is assigned to T-008.
2. **Recommendation.** Out of scope for T-008. The design helps a later purge by keeping every per-job file under `jobs/<job_id>/`, so a purge is one directory deletion that a later task audits. T-008 deletes only its own scratch and part files for the job it is handling, and the inbox file or files (`<id>.upload` or `<id>.part`) of one `InboxId` when the caller explicitly calls `inbox_discard` for that id (OD-16).
3. **Alternatives.** Add a purge API now (more R3 surface in an already large task).
4. **Security.** Residual: orphan staged files from abandoned jobs persist until a purge exists (stated in §10).
5. **Compatibility.** Deletion semantics on Windows (open handles, antivirus locks) belong to the purge task and T-020.
6. **Dependencies / migration.** None.
7. **Tests.** A test that no T-008 function deletes anything except the scratch and part files of the job it is handling and the `inbox/<id>.upload` or `inbox/<id>.part` file or files of the one `InboxId` named by an explicit `inbox_discard`.
8. **Owner decision.** OD-13: confirm that purge is a later task.

## 4. Recommended architecture

```
caller (dashboard / worker / test)
   |  BinaryIO + IngestConfig + optional PdfPassword
   v
core/ingest/service.py        ingest_pdf(...)  orchestration, typed errors
   |-- core/ingest/limits.py   IngestLimits (frozen, ceilings)
   |-- core/ingest/names.py    validate_upload_name (reject only, never persists)
   |-- core/ingest/paths.py    guard_workspace_path, safe dir creation (dir_fd, O_NOFOLLOW)
   |-- core/ingest/inbox.py    InboxId, InboxPolicy, inbox_save/open/discard/list/report (opaque ids only, no paths, no automatic deletion)
   |-- core/ingest/stage.py    stream -> scratch/.part, hash, cap, fsync, re-hash, atomic publish
   |-- core/ingest/probe.py    run_probe(): subprocess, timeout, rlimits, schema-checked JSON
   |      \-- core/ingest/_probe.py   child: PdfProbe adapter (pypdf, strict), decodes only /XRef and /ObjStm streams
   |-- core/ingest/secret.py   PdfPassword
   v
core/job_store.py             JobStore.ingest_job(...)  (Option A) one audit-first transaction
core/migrations.py            version 2: job_inputs
core/audit.py                 unchanged (ingest rejections use action "ingest.rejected", not "job.*")
```

Layering follows MS §4.3: `core/ingest` imports `core` modules only, the reader sits behind an adapter boundary, and the import-boundary test is extended to cover the new package. The probe is the only code that touches a PDF library.

## 5. Proposed API and data-flow design

Signatures are proposals for review; none are implemented.

### 5.1 Public API

```python
@dataclass(frozen=True, slots=True)
class IngestLimits:  # Q1; ceilings enforced in __post_init__; see the Q2 table for what is enforced
    max_bytes: int = 100 * 1024 * 1024
    max_pages: int = 300
    max_objects: int = 200_000  # fixed cap: may be lowered, never raised
    max_depth: int = 32  # fixed cap
    probe_timeout_s: float = 20.0  # fixed cap
    probe_memory_bytes: int = 512 * 1024 * 1024  # fixed cap; applied where the OS supports it


@dataclass(frozen=True, slots=True)
class IngestConfig:
    workspace_root: Path  # required, no default (Q7)
    inbox: InboxPolicy  # required, owner-chosen values, no hidden defaults (Q8a)
    limits: IngestLimits = IngestLimits()


@dataclass(frozen=True, slots=True)
class InputView:  # returned only after verification against the audit log
    job_id: str
    input_sha256: str
    size_bytes: int
    page_count: int
    encrypted: bool
    encryption: str  # none | rc4-40 | rc4-128 | aes-128 | aes-256
    sensitivity: str  # always "client_confidential" in T-008


class InboxId(str):  # created only by inbox_save: 32 lowercase hex characters (Q8)
    ...


@dataclass(frozen=True, slots=True)
class InboxPolicy:  # Q8a; proposals only, the owner chooses the values; ceilings enforced
    max_total_bytes: int  # proposal 1 GiB
    max_pending: int  # proposal 20
    abandoned_after_s: int  # proposal 7 days; used to LABEL, never to delete
    partial_after_s: int  # proposal 1 hour; used to LABEL, never to delete
    on_full: str = "REJECT_NEW"  # the only value in T-008


INBOX_SCAN_ENTRY_LIMIT = 1_000  # fixed constant in code, not measured (Q8a)
INBOX_REPORT_MAX_BYTES = 1024**3  # fixed 1 GiB hashing budget for inbox_report (Q8a)


@dataclass(frozen=True, slots=True)
class InboxListing:  # result of inbox_list
    entries: tuple[InboxEntry, ...]  # sorted by id, at most INBOX_SCAN_ENTRY_LIMIT
    truncated: bool  # True: more entries exist than were returned
    unrecognised_entries: int  # count only, no names; counted toward the scan bound


@dataclass(frozen=True, slots=True)
class InboxReport:  # result of inbox_report; read-only, never audited
    entries: tuple[InboxEntry, ...]  # classified entries only, sorted by id
    truncated: bool  # True if either bound stopped the report early
    truncation: tuple[str, ...]  # subset of ("scan_limit", "byte_budget"); empty if complete
    unclassified: int  # listed entries not classified because of the byte budget
    unrecognised_entries: int  # count only, no names; counted toward the scan bound


@dataclass(frozen=True, slots=True)
class InboxEntry:  # no name, no content
    inbox_id: InboxId
    size_bytes: int
    age_s: int
    state: str  # pending | partial (inbox_report adds: abandoned | redundant)


def inbox_save(
    config: IngestConfig, source: BinaryIO, audit: AuditLog
) -> InboxId: ...  # appends inbox.saved (Q8a)
def inbox_open(config: IngestConfig, inbox_id: InboxId) -> BinaryIO: ...  # id validated, no paths
def inbox_discard(
    config: IngestConfig, inbox_id: InboxId, audit: AuditLog
) -> bool: ...  # removes <id>.upload and/or <id>.part of THIS id; False = nothing existed (no-op)
def inbox_list(
    config: IngestConfig,
) -> InboxListing: ...  # at most INBOX_SCAN_ENTRY_LIMIT entries, sorted by id; read-only, unaudited
def inbox_report(
    config: IngestConfig, store: JobStore
) -> (
    InboxReport
): ...  # read-only, unaudited; scan bound plus INBOX_REPORT_MAX_BYTES, truncated flag


def ingest_pdf(
    store: JobStore,
    job_id: str,
    source: BinaryIO,
    *,
    config: IngestConfig,
    password: PdfPassword | None = None,
    upload_name: str | None = None,
    actor: str = "worker",
) -> InputView: ...


class JobStore:
    def ingest_job(self, job_id: str, record: InputRecord, *, key: str, actor: str) -> JobView: ...
    def get_input(self, job_id: str) -> InputView: ...  # verified; raises if absent or tampered


def verify_staged_input(config: IngestConfig, view: InputView) -> None:
    """Re-hash input/<sha256>.pdf; raise on mismatch. T-009 must call this before extraction."""
```

Typed errors (all subclasses of `IngestError`, messages fixed, never echoing name, content or password): `FileTooLarge`, `EmptyFile`, `NotAPdf`, `PageLimitExceeded`, `PasswordRequired`, `WrongPassword`, `UnsupportedEncryption`, `ActiveContentRejected`, `InspectionIncomplete`, `ProbeFailed`, `ProbeTimeout`, `PdfReaderUnavailable`, `InvalidUploadName`, `InvalidInboxId`, `InboxNotFound`, `InboxFull`, `IngestStorageError`, `AlreadyIngested`.

### 5.2 Data model (version 2 migration, proposal)

```sql
CREATE TABLE job_inputs (
    job_id TEXT PRIMARY KEY REFERENCES jobs(job_id),
    input_sha256 TEXT NOT NULL CHECK (length(input_sha256) = 64 AND input_sha256 NOT GLOB '*[^0-9a-f]*'),
    size_bytes INTEGER NOT NULL CHECK (size_bytes BETWEEN 1 AND 262144000),
    page_count INTEGER NOT NULL CHECK (page_count BETWEEN 1 AND 1000),
    encrypted INTEGER NOT NULL CHECK (encrypted IN (0, 1)),
    encryption TEXT NOT NULL CHECK (encryption IN ('none','rc4-40','rc4-128','aes-128','aes-256')),
    sensitivity TEXT NOT NULL CHECK (sensitivity = 'client_confidential'),
    layout_version INTEGER NOT NULL CHECK (layout_version = 1),
    commitment TEXT NOT NULL CHECK (length(commitment) = 64 AND commitment NOT GLOB '*[^0-9a-f]*')
);
```

`commitment = sha256("articlaw-input-v1\n" + canonical fields)`, matching T-006A's domain-separation style. No filename, no password, no path column exists.

### 5.3 Audit events

- INGEST transition (Option A): the existing event, with one added hash `inp = commitment`. Action names unchanged (`job.transition.ingested`).
- Rejections: `ingest.rejected` with `job_id`, `outcome = "failed"`, and `object_hashes = {"reason": sha256("articlaw-ingest-reason-v1\n" + code), "input_sha256": <if known>}`. The action does not begin with `job.`, so T-006A reconcile ignores it (F3). Whether to audit rejections at all is OD-14 (each append verifies the whole chain, so a flood of hostile uploads grows the log; recommended: audit rejections only for an existing job).

### 5.4 Data flow

1. Caller creates the job (`create_job`, audit-first, T-006A).
2. `ingest_pdf` (a source received earlier is opened with `inbox_open`): validate name and config; guard and create `jobs/<job_id>/{input,scratch}`.
3. Stream into `scratch/<random>.part` (O_EXCL, 0600), hash and count, stop at `max_bytes`.
4. fsync; re-read and re-hash; compare.
5. Tier 1 checks; Tier 2 probe (subprocess; password over stdin if supplied).
6. Atomic publish to `input/<sha256>.pdf`; delete the part file.
7. `store.ingest_job(...)`: one `BEGIN IMMEDIATE` transaction, audit-first, with the input row and the `inp` hash (Q4).
8. Return a verified `InputView`.

Later tasks: T-009 calls `store.get_input(job_id)` and `verify_staged_input(...)` first and fails closed if the input is missing, unverifiable or the file hash differs. This closes the "INGESTED with no input" gap (F5) for real workflows.

## 6. Dependency and migration summary

| Item | Needed by | Status |
|---|---|---|
| Migration version 2 (`job_inputs`) | Q4, Q5 | takes the next free registry version when prepared; version 1 never edited |
| `core/job_store.py` change (`ingest_job`, `get_input`, extended row and integrity checks) | Q4 Option A | edits R3-reviewed code; delta needs independent review (OD-5) |
| PDF reader (recommended `pypdf==6.17.0`, already pinned for `eval`) | Q2, Q3 | Disposition 26 Dec: selected as a **core** dependency (OD-3). NOT adopted: licence text, version and hash must be reviewed and recorded in docs/MODELS.md first, and no `pyproject.toml` change is made in this PR |
| `cryptography` (installed locally at 50.0.1; metadata licence "Apache-2.0 OR BSD-3-Clause") | Q3, AES-256 | Disposition: recorded as a **core** dependency (OD-4). NOT adopted: pending licence text, version, hash, `cffi` and Windows wheel review in docs/MODELS.md; no `pyproject.toml` change in this PR |
| Synthetic AES fixtures | Q3 | generated, never real data; method verified at implementation |

Licences quoted here are what the installed package metadata reports in the sandbox; they are not a licence review. Hashes have not been computed or recorded. The core-without-optional-deps CI job must keep passing. With `pypdf` and `cryptography` recorded as core dependencies, the `core-without-optional-deps` job installs the core dependencies, including `pypdf` and `cryptography`, but no extras (the optional groups such as `eval`). T-008 tests therefore exercise these two libraries and must not skip them for absence (unlike T-007, whose reader was an extra). The adapter boundary and the typed `PdfReaderUnavailable` fail-closed path stay as a defensive guard against a broken install (MS §4.3), not as an expected configuration. The exact job and dependency declarations are for the implementation PR, after the MODELS.md review.

## 7. Crash-recovery sequence

`J` = job, `S` = part file in `scratch/`, `F` = published `input/<sha256>.pdf`, `C` = committed INGESTED transition with the input row. Recovery is by calling `ingest_pdf` again with the same bytes; no separate recovery daemon exists.

| Crash point | State on disk and in the store | What the retry does |
|---|---|---|
| Before step 3 | J = CREATED; nothing staged | normal run |
| During step 3 or 4 | S partial or complete; no F; J = CREATED | a new random `.part` name is used; the old part file is an orphan: it stays until a later purge task (see Orphans below); T-008 does not sweep it |
| After step 5, before 6 | S complete and verified; no F; J = CREATED | re-stream and re-verify (the probe is repeated; it is deterministic and has no effect) |
| After step 6, before 7 | F present; J = CREATED | the new staging yields the same hash; publish finds F and discards the new part; commit proceeds |
| During step 7 (Phase 1 or 2) | inherited from T-006A: the audit event exists or not, the transaction rolled back or committed; reconcile decides with positive evidence (`DatabaseBehindAudit` if not provable) | the same idempotency key `ingest-<job_id>-<sha256[:16]>` replays; `ingest_job` returns the already committed result |
| After step 7 commit, before Phase 3 confirmation | C committed, `conf_state = 0` | replay or `reconcile()` completes the confirmation (T-006A) |
| After step 7, before return | C committed and confirmed | caller retries: replay returns the same `InputView` |

Orphans: part files and a published `F` whose commit never happened are harmless (no state references them) and are removed only by a later maintenance or purge task; T-008 itself removes its own part file on every error path it can reach. Different bytes for the same job after a crash: the first commit wins; the second raises `AlreadyIngested` and leaves the job unchanged. A storage failure (disk full, permission) raises `IngestStorageError` before step 7 and so can never leave a committed input without its file; the reverse (file without commit) is the harmless orphan above.

## 8. Security threat analysis

| # | Threat | Control | Residual |
|---|---|---|---|
| T1 | Path traversal or absolute path from a name, an inbox identifier or a caller | no caller string forms a path; names are validated and dropped; inbox identifiers are validated 32-hex tokens and the path is built by the code; guard with `lstat`, `dir_fd`, `O_NOFOLLOW`; job id and digest only | check-then-use race narrowed, not closed on Windows |
| T2 | Symlink, junction or hard-link planted in the workspace | guard rejects symlinks, reparse points and hard-linked staged files; workspace must be owner-private | an attacker who can write inside the workspace is out of scope (same as T-006A) |
| T3 | Oversized file or endless stream | cap enforced while streaming; hard ceilings | none beyond disk quota |
| T4 | Non-PDF renamed `.pdf` | magic and structure checks, probe; extension is never trusted | polyglot files that are valid PDFs |
| T5 | Parser denial of service (deep nesting, huge counts, loops) | the enforced rows of the Q2 table: our own page-tree traversal limits, the interpreter recursion limit at tested depths, strict parsing, the process-kill timeout, and on Linux the memory limit | Windows has no memory limit in T-008; construction-time object counting and the `/Size` prefilter are best effort |
| T6 | Decompression bomb | structural streams (`/XRef`, `/ObjStm`) are the only streams decoded; the library output cap maps to `InspectionIncomplete` (pinned version, re-tested on upgrade); on Linux the memory limit is the backstop; content, images and fonts are not decoded in T-008 | T-009 must add its own limits before decoding them |
| T7 | Active content (JavaScript, launch, embedded files) | all-object structural scan of resolved, name-normalised dictionaries, including objects inside object streams; anything not conclusively inspected is rejected | not general malware detection; superseded revisions are not inspected; the key list is a proposal (OD-10) |
| T8 | Password leakage (logs, DB, WAL, audit, temp files, argv, env, exceptions, repr) and guessing | opaque secret object; stdin pipe; fixed error text; audit schema bans password-like names; canary scan test; one stateless attempt per call | Python cannot wipe immutable `str` copies made by a caller; a password typed into a chat channel (T-016); **no online guessing limit is claimed** (offline guessing against the file is always possible; caller authentication is T-014 and T-016) |
| T9 | Client name in a filename or error | no filename persisted; fixed error messages | the UI layer may show names in memory |
| T10 | Forged or edited input row (size, page count, hash) | commitment bound to the audit event; writers and reads fail closed | someone who can write both database and audit log (unkeyed chain; T-006A limitation) |
| T11 | INGESTED job with no input or a replaced file | `get_input` verification and `verify_staged_input` before extraction | a file replaced after verification and before use (TOCTOU between T-008 and T-009; T-009 re-verifies per run) |
| T12 | Audit growth by hostile uploads | rejections audited only for existing jobs; each append is O(log size) (T-004) | log growth remains an operational concern (rotation is a later task) |
| T13 | Partial state after crash or disk full | order in §7; staging before commit; commit atomic and audit-first | orphan files until purge |
| T14 | Prompt injection through document text | T-008 never reads or interprets text; output is facts only | none in T-008 |
| T15 | Cloud leakage | classification fixed at CLIENT_CONFIDENTIAL; T-008 contains no network code (the probe process itself is not network-isolated, T17) | policy gate enforces later (T-017) |
| T16 | Approval or export bypass | T-008 adds no approval path and writes no APPROVED or EXPORTED state; AST boundary tests extended | none |
| T17 | Code execution inside the probe (reader vulnerability or supply chain) | process separation, pure-Python reader, pinned version and hash, minimal dependencies, review on upgrade (Q2a) | the child runs with the owner's privileges: it could read any workspace file and the password it was given, and use the network; no OS sandbox in T-008 |
| T18 | Inbox exhaustion and lingering client files | owner-set capacity limits as best-effort admission control (`REJECT_NEW`, counting `.part` and `.upload` files, a post-write check by the writer), read-only identification, explicit discard (Q8a) | **not a strict storage bound**: a crash during a save, or concurrent writers, can leave the inbox above its limit until the owner discards the leftovers; no automatic cleanup; strict enforcement would need a cross-process lock or reservation scheme that T-008 does not contain; `jobs/` growth is not limited |

## 9. Test and acceptance criteria (proposed for the guide entry)

Acceptance criteria (each needs a named test):
1. Path traversal names, reserved Windows names, ADS names, overlong names, zero-byte files, oversize files, non-PDFs renamed `.pdf`, truncated PDFs and wrong or missing passwords are rejected with distinct typed errors, and a rejected input leaves the job in CREATED with no input row and no staged file.
2. Hash vectors: SHA-256 of known inputs (including the empty string vector, the `abc` vector and a multi-chunk input) matches; the staged file hash equals the recorded hash.
3. An artefact scan after a password job (database and WAL, audit log, captured logs, staged and scratch files, process arguments and environment, exception text, `repr` of all objects) finds no password canary and no original-filename canary; repeated wrong-password calls store no counter and change no state (Q10).
4. RC4-128, AES-128 and AES-256 synthetic fixtures run against the real installed `pypdf` and `cryptography` (not skipped): correct password accepted, wrong password rejected; a simulated import failure of `cryptography` gives `UnsupportedEncryption`.
5. Each fault point of §7: no committed input without its file, no partial transition, retry converges, no duplicate row or audit event; T-006A reconcile still passes on the resulting store.
6. Tamper tests on `job_inputs` and the `inp` hash fail closed on write and read.
7. Every "enforced" row of the Q2 table has its named test, including the timeout kill (child gone), the Flate bomb, the nesting-depth matrix on 3.11 and 3.13, the strict-mode and warning-log rejections, the object-count check and the Linux memory test; best-effort rows are tested only to document their behaviour and are not counted as guarantees. The active-content tests of Q9 pass, including the compressed-object-stream, `#xx`-escaped, orphan-object and `InspectionIncomplete` cases, the F16 spy test and the raw-scan negative control.
8. Workspace guard tests (symlink, hard link, reparse-point simulation where possible, `..`, root inside a repo, modes).
9. No public function of `core/ingest` (and no new `JobStore` method) takes a filesystem path, relative path or file name as a location: an introspection test over their signatures allows only `IngestConfig.workspace_root` (validated trusted configuration), `upload_name` (validated and dropped), the job id (validated by the T-006A rule) and `InboxId`. `InboxId` and `inbox_open` are tested with hostile ids (`../x`, `a/b`, `a\b`, absolute paths, uppercase, 31 and 33 characters, non-ASCII digits, NUL, an empty string, a client-style file name), each raising `InvalidInboxId` before any filesystem call; a symlinked or hard-linked inbox file is refused. No function writes outside `jobs/<job_id>/` and `inbox/`. Deletions are limited to the handled job's scratch and part files and the `<id>.upload` or `<id>.part` file or files of the one `InboxId` named by an explicit `inbox_discard`.
10. The boundary tests of T-006A still pass unchanged (no approval path; no worker, lock or thread code); a new test asserts `core/ingest` does not import `tests`, `eval` or any network module.
11. Inbox policy tests (Q8a): invalid or above-ceiling policy values are rejected at construction; at `max_pending` and at `max_total_bytes` (counting `.part` files) `inbox_save` raises `InboxFull`, writes no kept file and deletes no existing file; a sequential save test shows the limit is not exceeded when a save returns; a concurrent-save test checks the invariants "every save either returns an id whose file exists or raises" and "the aggregate never exceeds `max_total_bytes` plus the number of test writers times `max_bytes`" (the documented bound, not a hard limit); a crash-during-save simulation (fault injected after the bytes are written and before the post-write scan) leaves a `.part` file that pushes the total over the limit, and the test asserts that the overshoot is real and documented, that `inbox_list` shows the file, that every later `inbox_save` is rejected with `InboxFull` while nothing is deleted, and that an explicit `inbox_discard` of that id restores admission; a test asserts that no wording or error text calls `max_pending` or `max_total_bytes` a hard or strict guarantee; no code path other than `inbox_discard` removes an inbox file (static check plus a behavioural fill-and-save test); crash simulations at the points of the Q8a table leave files that `inbox_list` shows, that `inbox_report` classifies as `pending`, `abandoned` (with an injected clock), `redundant` (after an ingest without a discard) or `partial`, with nothing deleted by either function; the listing and report expose only id, size, age and state; `inbox.saved` and `inbox.discarded` carry hashes only and no name, use no `job.` prefix, and `inbox.discarded` is absent for the `False` no-op; `inbox_list` and `inbox_report` append nothing (the audit log is byte-identical before and after); audit-failure tests for `inbox_save` (a fault injected into the append): with a working cleanup the file is removed, `IngestStorageError` is raised and no event exists; with the append AND the unlink both failing (an injected `PermissionError`, as a Windows sharing violation) `InboxSaveUnrecorded` is raised, the `.upload` remains, it is visible in `inbox_list` and `inbox_report`, it counts toward the limits, no `inbox.saved` event exists, the exception text contains no id, path or name, `inbox_discard` of that id removes it and appends `inbox.discarded` only; a failed append in `inbox_discard` raises `IngestStorageError` and a retry returns `False`; unrecognised-entry tests: with foreign files, a directory, a symlink and malformed names in `inbox/`, `inbox_list` and `inbox_report` return the right `unrecognised_entries` count and no name, none of them is opened, listed or deleted, a save refused for the scan bound states the count and contains no name, and the documented recovery (host-side removal, then list) restores admission; report-budget tests: with a test-lowered `INBOX_REPORT_MAX_BYTES` and uploads whose total exceeds it, `inbox_report` stops before reading the first file that would exceed the budget (a counting reader proves the bytes read never exceed the budget), returns `truncated = True` with reason `byte_budget` and the right `unclassified` count, never classifies an unhashed file as `abandoned` or `redundant`, hashes no `.part` file, and a report within budget is `truncated = False`; scan-bound tests: with more than `INBOX_SCAN_ENTRY_LIMIT` entries present (a test-lowered constant) `inbox_save` raises `InboxFull`, `inbox_list` and `inbox_report` return a sorted, bounded result with `truncated = True`, nothing is deleted, and discarding entries makes the listing complete again. `inbox_discard` contract tests: with only `<id>.upload` present it removes that file and returns `True`; with only `<id>.part` present it removes that file and returns `True`; with both present for the same id it removes both (and a fault injected between the two unlinks leaves a state that a retry completes); with neither present it returns `False`, raises nothing and changes nothing (calling it twice is the same); with other ids present, including ids that differ from the target by one character and files far older than any threshold, every file of another id is untouched and the directory listing changes only by the target id's files; hostile ids (`../x`, `a/b`, absolute paths, uppercase, wrong length, NUL, empty) raise `InvalidInboxId` before any filesystem call; a symlink or non-regular entry named `<id>.upload` or `<id>.part` is refused and its target is untouched; no function other than an explicit `inbox_discard` call deletes an inbox file, and `inbox_open` of a missing id or of a `.part`-only id raises `InboxNotFound`.
12. Probe-process claims (Q2a): the tests of Q2a pass, and neither the probe module docstring nor any typed error text states or implies network isolation, filesystem isolation or sandboxing (a test inspects those strings).
13. Whole suite, Ruff, format check, mypy (strict on `core`) and the secret scan pass on Python 3.11 and 3.13 and the `core-without-optional-deps` job.

R3 process: independent second-AI review of the new modules and of the `job_store.py` delta, with synthetic data only.

## 10. Known limitations and residuals of this design

- Linux only until T-020; the Windows containment is timeout-only and the path guard is best effort there.
- Orphan staged files persist until a purge task.
- The unkeyed audit chain and unauthenticated actor labels are inherited T-006A limitations.
- `get_input` and writer verification add to the O(total rows) per-write cost already accepted for T-006A.
- Passwords cannot be fully erased from Python memory, and T-008 offers no password-guessing limit (Q10).
- Resource limits: the memory limit is Linux only, the `/Size` prefilter and construction-time object counting are best effort, and library caps and recursion behaviour are version-specific and must be re-tested on every upgrade of the PDF reader (Q2 table).
- The probe is process separation only: no network isolation, no filesystem isolation, no OS sandbox; Windows has timeout-only containment; code execution inside the probe would run with the owner's privileges (Q2a).
- Orphan scratch and `.part` files left by a crash in `jobs/<job_id>/scratch/` remain until a later purge task; T-008 removes only the part file of the call it is handling, on error paths it reaches (Q11).
- Inbox audit events are best-effort evidence: a crash between the file operation and the audit append leaves no event. Reports and listings are not audited. If the `inbox.saved` append fails and the cleanup unlink also fails (for example a sharing violation on Windows), a complete upload can remain with no event and an id the caller never received (`InboxSaveUnrecorded`); the owner finds it through `inbox_list` or `inbox_report` and removes it with `inbox_discard` (Q8a).
- Inbox scans are bounded by the fixed `INBOX_SCAN_ENTRY_LIMIT` (a proposal, not measured), separately from the best-effort `max_pending`; above it saves are refused and listings are marked `truncated`. Malformed or foreign entries count toward the bound and cannot be removed through the inbox API; T-008 reports only their count (`unrecognised_entries`) and leaves removal to a host-side administrator (Q8a). `inbox_report` has a further fixed 1 GiB hashing budget (`INBOX_REPORT_MAX_BYTES`): it stops before exceeding it and marks its result `truncated`, so a report on a large inbox may be incomplete (Q8a).
- The inbox has no automatic cleanup: abandoned uploads and `.part` files left by a crash persist until the owner discards them. `max_pending` and `max_total_bytes` are best-effort admission control, not a strict storage bound: a crash during a save or concurrent writers can leave the inbox above its configured limit; later saves are rejected until the owner frees space; strict enforcement would need a cross-process lock or reservation scheme that T-008 does not contain (Q8a).
- Active-content detection covers the listed keys in the final revision under a conforming reader; it is not general malware detection (Q9).
- Active-content rejection may reject a rare legitimate statement; the owner can relax it later.
- Licences and hashes of the selected dependencies (`pypdf`, `cryptography`) are not reviewed here; both remain subject to the docs/MODELS.md review before adoption.

## 11. Owner decisions and recorded dispositions

Proposed identifiers (not entries in docs/DECISIONS.md; the owner or architect may assign D-numbers). "Disposition" records the owner's instruction of 26 Dec 2026 to this PR; it is not yet in docs/DECISIONS.md and adopts nothing by itself.

| ID | Decision | Recommended | Disposition (26 Dec 2026) |
|---|---|---|---|
| OD-1 | Default and ceiling values for file size, pages, objects, depth, time, memory | 100 MiB / 300 pages defaults; 250 MiB / 1000 pages ceilings; fixed probe caps (see right) | Accepted: 100 MiB / 300 pages defaults, 250 MiB / 1000 pages ceilings; fixed caps of 200 000 objects, depth 32, 20 s and 512 MiB (where supported) that configuration may lower but never raise. All values are proposals, not measurements |
| OD-2 | Run the structural probe in a separate subprocess: accept process separation plus timeout kill; accept that the memory limit is Linux-only and Windows has timeout-only containment until T-020; accept that there is NO network isolation, NO filesystem isolation and NO OS-level sandbox in T-008; accept the enforced-versus-best-effort classification of the Q2 table | yes | Accepted, including: no filesystem or network isolation, not a sandbox |
| OD-3 | PDF reader for T-008 and whether it is core or an optional extra; this does not decide O-07 for T-009 | `pypdf==6.17.0`, pending licence text and hash review | `pypdf` as a **core** dependency; subject to licence and hash review in docs/MODELS.md before adoption |
| OD-4 | Adopt `cryptography` for AES-256, or support only the pure-Python schemes | adopt, pending licence and hash review | Adopt for AES-256 as a **core** dependency; subject to licence, version, hash, `cffi` and Windows wheel review in docs/MODELS.md before adoption |
| OD-5 | How the input is recorded: Option A (extend the T-006A writer, atomic), B (separate events) or C (audit-only) | A, with an independent R3 review of the `job_store.py` delta | Option A (atomic, audit-first); the `job_store.py` delta still needs independent R3 review |
| OD-5b | After T-008, keep `advance_stage(Stage.INGEST)` available outside tests, or require an input record | keep for the dummy pipeline; T-009 must call `get_input` and fail closed | Keep the dummy INGEST transition; T-009 must verify the input for real workflows |
| OD-6 | Sensitivity stored in `job_inputs`, fixed to `client_confidential` | yes | Accepted |
| OD-7 | No original filename persisted anywhere | yes | Accepted |
| OD-8 | Workspace layout, modes, a new guard module, `guard_db_path` untouched | yes | Accepted |
| OD-9 | Treat `jobs/<job_id>/` as scratch space for content-addressed staging before commit (otherwise an outbox task must come first) | yes | Accepted: stage content-addressed files inside the job directory before commit |
| OD-10 | PDF only in T-008; reject rather than warn on active content; the proposed key list (Q9); reject anything not conclusively inspected (`InspectionIncomplete`); accept that only the final revision is inspected | yes | Accepted: PDF only; reject active content and incomplete inspection |
| OD-11 | Password attempts: T-008 makes one attempt per call and claims no attempt limit (Q10); or add a persisted per-job counter labelled a non-security speed bump | no limit claim | One attempt per call; no attempt limit claimed |
| OD-12 | When the password is no longer in memory later, fail closed with `PasswordRequired` and consume no retry slot | yes | Accepted: fail closed when a password is unavailable |
| OD-13 | Retention and purge are a later task | yes | Accepted: general retention and purge deferred to a later task; orphan scratch files remain until then |
| OD-14 | Audit rejected inputs (only for an existing job) | yes, with a fixed reason-code hash and no filename | Accepted: audit rejected inputs for existing jobs using fixed reason hashes |
| OD-15 | Claim and `READY` status, and the independent reviewer for this R3 task | owner | **Open.** Not covered by the 26 Dec instruction; remains an owner decision |
| OD-16 | Inbox interface: opaque `InboxId` with `inbox_save`, `inbox_open` and `inbox_discard` (recommended), or stream-only with no inbox helper; and whether T-008 may delete the file or files of one inbox id (`.upload` or `.part`) when the caller calls `inbox_discard`, with a missing id being an idempotent no-op | `InboxId` interface; explicit discard only | Accepted: opaque inbox ID interface with explicit discard |
| OD-17a | Inbox limits: `max_total_bytes`, `max_pending`, `abandoned_after`, `partial_after` and their ceilings; `REJECT_NEW`; no automatic deletion; best-effort versus strict enforcement | proposals: 1 GiB, 20 files, 7 days, 1 hour; ceilings 20 GiB, 1000 files; `REJECT_NEW`; no automatic deletion; best-effort accepted | Accepted as proposed: 1 GiB / 20 files, 20 GiB / 1000-file ceilings, 7-day / 1-hour age labels, `REJECT_NEW`, best-effort aggregate enforcement, no automatic deletion. The separate scan bound is a fixed code constant (Q8a) |
| OD-17b | Whether inbox saves and discards are audited | audit with hashes only | Audit saves and actual discards with hashes only; reports and listings are not audited |
| OD-17c | Whether a plan-then-apply bulk cleanup helper is wanted | no bulk helper in T-008 | Deferred; not part of T-008 |

Strict cross-process enforcement of the inbox limits is not part of these dispositions. It would be a later task and must not be confused with T-006B's file-lock facility (D-043): a lock is one possible mechanism, a reservation scheme (fixed slots with their own crash-reclaim rule) is another and may need its own scoping.

Not READY. Before T-008 can be set `READY`: every one of OD-1 to OD-17 (including OD-5b and OD-17a to 17c) has an explicit owner disposition, which today leaves OD-15 open and the dependency reviews outstanding; the T-008 section of docs/IMPLEMENTATION_TASK_GUIDE.md and docs/TASKS.md is updated to the decided scope in one reviewed PR; the dependency records are prepared in docs/MODELS.md (licence text read, version and hash recorded, for `pypdf` and `cryptography`); the migration version is confirmed free. A documentation update alone does not make T-008 `READY`. T-006B is independent and is not a prerequisite or a part of this work. Implementation of T-008 still requires its own independent R3 review, including the `job_store.py` delta (OD-5).
