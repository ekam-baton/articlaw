# T-008 design record: document ingestion and workspace safety (Owner Decision Pack)

**Status: DRAFT design record for independent review. Nothing here is implemented, accepted or approved.** It changes no task status: T-008 stays `BACKLOG` and is NOT `READY`. It adopts no dependency and edits no shared ledger, decision record or implementation file. It is a proposal for the owner and the independent reviewer; every "recommended" item below is a proposal until the owner decides.

Prepared 23 Dec 2026 against `main` at `d923d6f` (PR #25 merged; T-006A and T-007 merged). Spec references use "MS §n" (docs/MASTER_SPECIFICATION.md); the task entry is in docs/TASKS.md and docs/IMPLEMENTATION_TASK_GUIDE.md (T-008, R3, depends on T-004 and T-006A, both `MERGED`). This record answers the eleven open questions of the T-008 readiness assessment in docs/TASKS.md (23 Dec 2026 note) and keeps their numbering (Q1 to Q11).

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
| F11 | The only PDF libraries in the repository are evaluation-only pins in the `eval` extra: `pypdf==6.17.0` (package metadata: BSD-3-Clause), `reportlab==5.0.1`, `Pillow==13.0.0`, `openpyxl==3.1.5`. The base package has no runtime dependency. CI has a `core-without-optional-deps` job. | `pyproject.toml`, docs/MODELS.md | Any PDF reader used by T-008 is a new core or optional dependency and needs the AGENTS.md rule 13 review. |
| F12 | The T-007 encrypted fixture is RC4-128 (`layout_a_protected_001`, documented synthetic password). AES is not covered. | docs/agent_handoff/T-007.md, limitation 2 | AES fixtures are needed (Q3). |
| F13 | Observed in the sandbox with pypdf 6.17.0 and in-memory synthetic PDFs: `PdfWriter.encrypt(..., algorithm=)` produced RC4-128, AES-128 and AES-256; a wrong password returned `0` (`NOT_DECRYPTED`) and the right one a non-zero value (`2`, because the test used one password as both user and owner password) for all three. With the `cryptography` package blocked from import, RC4-128 and AES-128 still decrypted (pure-Python paths) and AES-256 raised `DependencyError`. These are observations from one run, not a licence or hash review. | experiment, 23 Dec 2026 (no files written) | AES-256 needs the `cryptography` package. Packages' licences are as reported by installed metadata only (see §10). |
| F14 | A reader must decrypt before `PdfReader.pages` works, so the page count of an encrypted PDF is available only after a successful decrypt with pypdf (the page-tree `/Count` could be read raw, but that is hostile-parser territory). | pypdf behaviour observed | Page-limit enforcement for encrypted files happens after authentication (Q1, Q2). |

## 2. Decision matrix (summary)

"OD" means an explicit owner decision is required (numbered in §11). Detail for each row is in §3.

| Q | Issue | Recommended solution (short) | Main alternative | New dependency? | Migration? | Owner decision |
|---|---|---|---|---|---|---|
| Q1 | Numeric limits | A frozen `IngestLimits` config object; defaults 100 MiB, 300 pages; hard ceilings 250 MiB, 1000 pages that configuration cannot exceed; zero bytes always rejected | Fixed constants | no | no | OD-1 (values) |
| Q2 | Limits "before parsing" vs needing a parser | Two tiers: byte-level checks first with the standard library only; then a bounded structural probe by an isolated subprocess that never decodes content streams | In-process pypdf; or raw-byte heuristics only | pypdf (OD-3) | no | OD-2 (isolation), OD-3 (library) |
| Q3 | Encryption and wrong passwords | Support what the chosen library decrypts, require `cryptography` for AES-256, reject unsupported schemes explicitly, add synthetic RC4, AES-128 and AES-256 fixtures | RC4 and AES-128 only (no extra dependency) | `cryptography` (OD-4) | no | OD-4 |
| Q4 | How input is recorded | Option A: one atomic, audit-first writer call that performs the INGEST transition and writes the input row, bound by a commitment hash in the audit event | Option B: separate `ingest.*` audit events plus table; Option C: audit-only | no | yes (version 2) | OD-5 |
| Q5 | Where CLIENT_CONFIDENTIAL is stored | A `sensitivity` column in the new `job_inputs` row, included in the commitment; always `client_confidential` at ingestion; never changed by T-008 | A column on `jobs` | no | same migration | OD-6 (confirm) |
| Q6 | Filename policy and Windows paths | Persist NO original filename anywhere; the stored name is derived from the content hash; a supplied name is only validated, then dropped | Store a hashed or user-supplied label | no | no | OD-7 |
| Q7 | Workspace root, layout, mode, guard reuse | Explicit required root, fixed layout `jobs/<job_id>/input|scratch`, 0700/0600 on POSIX, a new generic guard in `core/ingest/paths.py`, `guard_db_path` untouched | Refactor `guard_db_path` into a shared helper | no | no | OD-8 |
| Q8 | Ingest interface and callback boundary | Stream-based API; stage content-addressed into the job's private directory BEFORE the commit, idempotently; the commit is the single audit-first writer call; no post-commit step is needed | Outbox | no | no | OD-9 |
| Q9 | Accepted types and hostile PDFs | PDF only; reject active content; never decode streams; subprocess probe with time and memory limits | Accept images and spreadsheets now | no | no | OD-10 |
| Q10 | Password interface | Opaque in-memory secret object, never persisted, passed to the probe over a pipe, bounded attempts; what happens after a restart is an explicit decision | Persist an encrypted password | no | no | OD-11, OD-12 |
| Q11 | Retention and purge | Out of scope; keep everything under one job directory so a later purge is one audited deletion | Include purge | no | no | OD-13 (confirm) |

## 3. Per-question analysis

Each question has the eight requested parts: (1) the issue, (2) recommended solution, (3) alternatives, (4) security, (5) compatibility including Windows, (6) dependencies and migration, (7) required tests, (8) owner decision.

### Q1. Numeric limits

1. **Issue.** The guide requires size and page-count limits and "oversized files" rejected, but gives no numbers and does not say whether they are configuration.
2. **Recommendation.** `IngestLimits(max_bytes, max_pages, ...)` is a frozen dataclass passed explicitly (no environment lookup, no global). Proposed defaults, NOT derived from measurement: `max_bytes = 100 MiB`, `max_pages = 300`. Hard ceilings in code that a configuration cannot exceed: 250 MiB and 1000 pages. A zero-byte file is always rejected. Values below the ceilings are allowed, values above fail construction. Other probe limits live in the same object: maximum indirect objects (proposed 200 000), maximum catalog and page-tree recursion depth (proposed 32), probe wall-clock timeout (proposed 20 s), probe memory (proposed 512 MiB where the OS supports it).
3. **Alternatives.** Fixed constants (simpler, but a firm with large scanned statements needs a code change); no ceiling (rejected: a hostile or buggy caller defeats the purpose).
4. **Security.** The size cap is enforced while streaming (never trusting a declared length), so a hostile source cannot fill the disk. Ceilings stop a misconfiguration becoming a denial of service.
5. **Compatibility.** Pure Python; identical on Windows. Memory limits are OS-dependent (Q2).
6. **Dependencies / migration.** None.
7. **Tests.** Boundary tests at max-1, max, max+1 bytes and pages; zero bytes; configuration above the ceiling raises; limit enforced on a stream of unknown length that keeps producing data; a limits object cannot be mutated.
8. **Owner decision.** OD-1: confirm or change the defaults and the ceilings.

### Q2. "Limits enforced before parsing" versus the need for a PDF reader

1. **Issue.** The guide says limits are enforced before parsing and PDFs are hostile input, but page count and encryption cannot be known without reading PDF structure, and no PDF library is chosen (O-07, MS §13). MS §13 lists pdfplumber/pdfminer.six, pypdfium2 and pypdf as candidates for native extraction, to be decided "in T-009".
2. **Recommendation (two tiers).**
   - **Tier 1, no parser, standard library only.** Size cap (while streaming), zero-byte check, magic bytes: `%PDF-` within the first 1024 bytes (the PDF specification tolerates leading bytes), a plausible `%%EOF` marker in the last 1024 bytes, no NUL-only or all-text content. This is checked on the staged file in the job's private directory.
   - **Tier 2, bounded structural probe.** A small module `core/ingest/_probe.py` is run as a separate Python process (`python -I -m core.ingest._probe`, arguments contain no path content that identifies a client: the staged file is opened by file descriptor or by its fixed hash-derived name). The probe uses the chosen PDF reader only to read the xref and page tree, the encryption dictionary, and the catalog flags for active content. It NEVER decodes content streams or images. It returns one small JSON object (version, encrypted flag, encryption algorithm label, page count, flags) on stdout, capped at 4 KiB. The parent applies a wall-clock timeout and kills the process on expiry. On POSIX, `resource.setrlimit` (address space, CPU time) is applied in the child; on Windows, the standard library offers no equivalent, so only the timeout applies (documented, T-020 to validate).
   - The reader is behind a small protocol (`PdfProbe`) with the pypdf adapter loaded lazily, following MS §4.3 (adapters, lazy imports, `NOT_INSTALLED` instead of an import crash). If no reader is installed, ingestion fails closed with a typed `PdfReaderUnavailable`; it never skips validation.
3. **Alternatives.** (a) In-process pypdf: simpler, but a parser hang or memory blow-up takes the worker or dashboard down and cannot be killed from Python. (b) Raw-byte heuristics only (regex `/Encrypt`, `/Count`): no dependency, but trivially fooled by a hostile file, so it would give false confidence for an R3 task. (c) `pypdfium2` (native PDFium, BSD-3-Clause/Apache-2.0 per metadata) or `pikepdf` (MPL-2.0 per metadata, native QPDF): faster and more complete, but native code parsing hostile input is a larger memory-safety attack surface and licence terms need closer review. (d) `pdfminer.six` (MIT per metadata): extraction-oriented, pulls in `cryptography`.
4. **Security.** Isolation contains hangs and memory exhaustion. The probe has no network code, receives no document text, and returns only fixed-shape facts. A pure-Python reader cannot corrupt memory but can still be slow or recurse deeply: the limits object bounds objects, depth and time. Page limit for an encrypted file is checked after successful authentication (F14); until then only the byte-level size limit applies.
5. **Compatibility.** `subprocess` with a list argument (no shell) works on Windows. `resource` is POSIX only, so Windows gets timeout-only containment in T-008 (stated, not hidden). `python -I` isolates the child from the user's site directory and environment.
6. **Dependencies / migration.** Needs a PDF reader: recommended `pypdf` (already pinned at 6.17.0 in the `eval` extra; package metadata reports BSD-3-Clause; pure Python; no required native dependency). Adopting it for core use is a dependency change that needs the AGENTS.md rule 13 record (version, licence text read by the owner, hash) and a decision whether it becomes a core dependency or an optional `ingest` extra. This does not settle O-07: pypdf stays one of the T-009 candidates. No migration.
7. **Tests.** Tier 1: non-PDF renamed `.pdf`, text file, truncated header, missing `%%EOF`, leading garbage within and beyond 1024 bytes. Tier 2: hand-written hostile fixtures (deep page-tree nesting, enormous `/Count`, huge object count, reference loops, a probe that sleeps to trigger the timeout), assert typed errors and that the child process is gone (no leak). A fake probe verifies the parent logic without any PDF library; a missing-library test proves fail-closed. A static test asserts the probe never calls a stream-decoding function.
8. **Owner decision.** OD-2 (subprocess isolation, accepting timeout-only containment on Windows for now) and OD-3 (which reader and whether core or optional).

### Q3. Encrypted PDFs and the wrong-password criterion

1. **Issue.** "Wrong passwords are rejected" needs a library that can authenticate. T-007 fixtures are RC4-128 only. AES schemes are common in practice but are not covered by any fixture.
2. **Recommendation.** The probe reports an `encryption` label (`none`, `rc4-40`, `rc4-128`, `aes-128`, `aes-256`, `unsupported`) and authenticates when a password is supplied. Encrypted and no password: typed `PasswordRequired`. Wrong password: typed `WrongPassword` (one generic message, no hint whether a password exists). Unsupported scheme or missing decryption dependency: typed `UnsupportedEncryption` (never "treat as unencrypted"). A decrypted copy is NEVER written to disk: the staged file is always the original bytes. Add synthetic RC4-128, AES-128 and AES-256 fixtures (extend the T-007 generator or a T-008 fixture helper under `eval/`; password is a documented synthetic string; no real data).
3. **Alternatives.** Support RC4 and AES-128 only and reject AES-256 (F13 showed these decrypt without `cryptography`): fewer dependencies, but a document protected with AES-256 would be rejected and the user would see a failure for a legitimate file. Strip encryption on ingest and store a decrypted copy: rejected (stores an unprotected client document and weakens the "password only in memory" rule).
4. **Security.** Authentication result is never logged with the password. Error text is fixed. The audit event for an accepted encrypted file records only a hashed label of the scheme, never the password or a password-derived value (the audit schema also forbids such names, F2). No password hash is stored anywhere: a stored hash of a low-entropy password would make offline guessing trivial.
5. **Compatibility.** `cryptography` ships platform wheels; its licence per installed metadata is "Apache-2.0 OR BSD-3-Clause"; it needs `cffi`. Wheel availability for the target Windows Python must be checked at adoption (T-020). Pure-Python fallbacks cover RC4 and AES-128 (F13) if the owner prefers not to adopt it.
6. **Dependencies / migration.** `cryptography` would be a new pinned dependency (version, licence, hash in docs/MODELS.md). No migration; `job_inputs` stores only the scheme label.
7. **Tests.** For each of RC4-128, AES-128, AES-256: correct password accepted; wrong password rejected; no password rejected; page count read after authentication. With `cryptography` blocked: AES-256 gives `UnsupportedEncryption` (not a crash, not "accepted"). Artefact scan after a password job: database, audit log, log output, staged files, subprocess arguments, environment and exception strings contain no password canary.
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
     jobs/<job_id>/
       input/<sha256>.pdf            # immutable staged original, content-addressed
       scratch/<random>.part         # in-progress copies only, swept on success or failure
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
   - **Interface.** The input is a binary stream, never a caller-supplied path: `ingest_pdf(store, job_id, source: BinaryIO, *, config, password=None, actor="worker")`. A helper `open_inbox_file(config, relative_name)` may open a file only inside `<workspace>/inbox/` through the same guard, for a dashboard or Telegram handler that has already downloaded a file there. No function accepts an arbitrary path.
   - **Order (§7).** Stream to `scratch/<random>.part`, hashing and counting while writing, enforce the size cap while streaming, fsync; re-read and re-hash the part file and compare; run Tier 1 and Tier 2; atomically publish to `input/<sha256>.pdf` (content-addressed: if the destination already exists with the same hash the part is discarded); then ONE call `store.ingest_job(...)`. There is no step after the commit that changes anything external, so no outbox and no post-commit hook is needed.
   - **Why this respects T-006A.** The preparation (steps up to publish) is repeatable: the same bytes produce the same path, so repeating is a no-op. It has no externally visible effect: the job directory is private and the file is not referenced by any state until the commit. The transition itself stays audit-first and at-most-once (the idempotency key is derived from the job id and the input hash). The T-006A contract wording says the callback "must not write files outside scratch space"; the staged input lives inside the job's own private directory, so this design treats `jobs/<job_id>/` as the job's scratch tree. That interpretation is an explicit owner decision (OD-9). If the owner rejects it, the alternative is to stage only in `scratch/` and perform the content-addressed publish as an owner-approved outbox step, which needs a separate scoping task first (T-006A handoff).
   - **Pipeline integration.** The ingest function performs the INGEST transition itself, so a pipeline run that starts afterwards begins at EXTRACT. `run_pipeline` and `prepare_stage` are unchanged; T-008 never passes file handles through the callback (the callback receives only a `Stage`, F6).
3. **Alternatives.** Path-based API (arbitrary filesystem access; rejected); outbox (correct for post-commit effects, but the ingest effect must precede the commit, so an outbox adds machinery without benefit); copy after commit (a committed INGESTED job could have no file after a crash; unacceptable).
4. **Security.** Validation fails closed before any state change: a rejected input leaves the job in CREATED with no input row (the caller may retry or cancel). Disk-full and I/O errors raise `IngestStorageError`, remove the part file on a best-effort basis, and never produce a partial committed state. Typed errors never contain the file name, content or password.
5. **Compatibility.** Stream reads with a fixed chunk size behave the same on Windows; text-mode pitfalls are avoided by `BinaryIO` only.
6. **Dependencies / migration.** Uses Q4's migration and API.
7. **Tests.** Crash-injection at each step (§7); orphan part files and orphan published files leave the job usable and a retry succeeds; a repeated call with the same bytes is idempotent; a second call with different bytes on an already INGESTED job is refused; no function accepts a path (signature test); the callback receives no file handle; the T-006A callback tests still pass.
8. **Owner decision.** OD-9: confirm that the job's private directory counts as scratch space for staging, or require an outbox first.

### Q9. Accepted file types and hostile-PDF handling

1. **Issue.** "PDF only?" and how to treat decompression bombs, active content, time limits and isolation are not specified.
2. **Recommendation.** T-008 accepts PDF only (workflow W1). Other types (images, XLSX, CSV for later workflows such as invoices) are added by the task that needs them through a type registry, not now. Reject, with explicit typed errors: missing or malformed header or `%%EOF`; encrypted without a usable password; page or object limit exceeded; probe timeout; and active content in the catalog (`/OpenAction`, `/AA`, `/Names` entries for `JavaScript` or `EmbeddedFiles`, and page annotations with `Launch`, `JavaScript` or `SubmitForm` actions, scanned up to the page limit). Bank statements never need them, so rejection is the safe default; the owner may later allow a recorded warning instead. The probe never decodes streams, so decompression bombs are not triggered in T-008. T-009 must carry its own stream-size limits (recorded as a note for T-009).
3. **Alternatives.** Accept everything and flag; accept images now (scope creep, wider attack surface); ignore active content (leaves a rejected-by-default control off).
4. **Security.** The probe runs with time and memory limits, has no network access in its code, and its output is schema-checked by the parent. Any unexpected output, non-zero exit or oversize output is a rejection, never a pass.
5. **Compatibility.** As Q2.
6. **Dependencies / migration.** None beyond Q2.
7. **Tests.** Hand-written PDFs each carrying one active-content marker (rejected), a clean PDF (accepted), a PDF with an incremental update, a linearised-looking header, a truncated xref (rejected), a probe returning garbage (rejected), timeout (rejected and child gone).
8. **Owner decision.** OD-10: PDF only; reject rather than warn on active content.

### Q10. In-memory password interface

1. **Issue.** The interface, attempt limits, clearing, and what happens to a job whose password was lost (for example after a restart) are unspecified.
2. **Recommendation.** `PdfPassword` is an opaque object: stores the secret in a `bytearray`, `repr`/`str` return a fixed placeholder, pickling and copying raise, `clear()` overwrites the buffer and is called in a `finally` after use (best effort: Python `str` objects handed in by a caller cannot be wiped, MS §5 says "where feasible"). The probe receives the password on its standard input pipe (never in arguments, the environment, a temporary file, a log, an exception or an audit field) and closes the pipe immediately. `ingest_pdf` makes ONE authentication attempt per call; a caller (UI) may retry, and a per-job in-memory limit (proposed 5 attempts) in the ingest session object stops guessing through the interface. After ingestion T-008 does not keep the password. T-009 needs it again to read an encrypted statement; the owner chooses what happens when it is no longer in memory (OD-12): recommended, T-009 fails closed with `PasswordRequired` before consuming retry budget, and the user supplies it again; the alternative of marking the job FAILED uses a retry slot (the retry budget is 3, `MAX_RETRIES` in `core/state_machine.py`) and is worse for the user.
3. **Alternatives.** Store the password encrypted (violates "never persisted" and AGENTS.md rule); keep it in an OS keyring (persistence by another name; also a prompt-injection-adjacent target); pass it to the probe in an environment variable (visible to the process table and inherited).
4. **Security.** The audit schema already refuses password-like hash names (F2). Tests assert absence in every artefact (database, WAL, audit log, logs, staged and scratch files, subprocess arguments and environment, exception strings, `repr` of every object). A password typed into Telegram is itself a leakage channel; the T-016 task must treat that separately (note for T-016, not solved here).
5. **Compatibility.** Pipes work on Windows. Memory wiping is best effort on every platform.
6. **Dependencies / migration.** None.
7. **Tests.** Canary-password scan as above; `repr`, `str`, `pickle`, `copy` safety; `clear()` zeroes the buffer; attempt limit; the probe command line is asserted password-free.
8. **Owner decision.** OD-11: attempt limit and the "one attempt per call" rule. OD-12: the behaviour when the password is no longer in memory (recommended: re-prompt, no retry slot used).

### Q11. Retention and purge

1. **Issue.** MS §5 says files are retained until the owner purges them and a purge records what was deleted and when. No purge task is assigned to T-008.
2. **Recommendation.** Out of scope for T-008. The design helps a later purge by keeping every per-job file under `jobs/<job_id>/`, so a purge is one directory deletion that a later task audits. T-008 deletes only its own failed scratch files.
3. **Alternatives.** Add a purge API now (more R3 surface in an already large task).
4. **Security.** Residual: orphan staged files from abandoned jobs persist until a purge exists (stated in §10).
5. **Compatibility.** Deletion semantics on Windows (open handles, antivirus locks) belong to the purge task and T-020.
6. **Dependencies / migration.** None.
7. **Tests.** A test that no T-008 function deletes anything outside `scratch/` of the job it is handling.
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
   |-- core/ingest/stage.py    stream -> scratch/.part, hash, cap, fsync, re-hash, atomic publish
   |-- core/ingest/probe.py    run_probe(): subprocess, timeout, rlimits, schema-checked JSON
   |      \-- core/ingest/_probe.py   child: PdfProbe adapter (pypdf), structure only, no stream decoding
   |-- core/ingest/secret.py   PdfPassword
   v
core/job_store.py             JobStore.ingest_job(...)  (Option A) one audit-first transaction
core/migrations.py            version 2: job_inputs
core/audit.py                 unchanged (ingest rejections use action "ingest.rejected", not "job.*")
```

Layering follows MS §4.3: `core/ingest` imports `core` modules only, the reader is an optional adapter loaded lazily, and the import-boundary test is extended to cover the new package. The probe is the only code that touches a PDF library.

## 5. Proposed API and data-flow design

Signatures are proposals for review; none are implemented.

### 5.1 Public API

```python
@dataclass(frozen=True, slots=True)
class IngestLimits:  # Q1; ceilings enforced in __post_init__
    max_bytes: int = 100 * 1024 * 1024
    max_pages: int = 300
    max_objects: int = 200_000
    max_depth: int = 32
    probe_timeout_s: float = 20.0
    probe_memory_bytes: int = 512 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class IngestConfig:
    workspace_root: Path  # required, no default (Q7)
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

Typed errors (all subclasses of `IngestError`, messages fixed, never echoing name, content or password): `FileTooLarge`, `EmptyFile`, `NotAPdf`, `PageLimitExceeded`, `PasswordRequired`, `WrongPassword`, `UnsupportedEncryption`, `ActiveContentRejected`, `ProbeFailed`, `ProbeTimeout`, `PdfReaderUnavailable`, `InvalidUploadName`, `IngestStorageError`, `AlreadyIngested`.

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
2. `ingest_pdf`: validate name and config; guard and create `jobs/<job_id>/{input,scratch}`.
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
| PDF reader (recommended `pypdf==6.17.0`, already pinned for `eval`) | Q2, Q3 | NOT approved; version, licence text and hash to be recorded in docs/MODELS.md; core or optional extra to be decided (OD-3) |
| `cryptography` (installed locally at 50.0.1; metadata licence "Apache-2.0 OR BSD-3-Clause") | Q3, AES-256 | NOT approved; same review (OD-4) |
| Synthetic AES fixtures | Q3 | generated, never real data; method verified at implementation |

Licences quoted here are what the installed package metadata reports in the sandbox; they are not a licence review. Hashes have not been computed or recorded. The core-without-optional-deps CI job must keep passing: the reader is imported lazily and its tests skip explicitly when it is absent (as T-007 does).

## 7. Crash-recovery sequence

`J` = job, `S` = part file in `scratch/`, `F` = published `input/<sha256>.pdf`, `C` = committed INGESTED transition with the input row. Recovery is by calling `ingest_pdf` again with the same bytes; no separate recovery daemon exists.

| Crash point | State on disk and in the store | What the retry does |
|---|---|---|
| Before step 3 | J = CREATED; nothing staged | normal run |
| During step 3 or 4 | S partial or complete; no F; J = CREATED | a new random `.part` name is used; the old part file is an orphan (swept: see below) |
| After step 5, before 6 | S complete and verified; no F; J = CREATED | re-stream and re-verify (the probe is repeated; it is deterministic and has no effect) |
| After step 6, before 7 | F present; J = CREATED | the new staging yields the same hash; publish finds F and discards the new part; commit proceeds |
| During step 7 (Phase 1 or 2) | inherited from T-006A: the audit event exists or not, the transaction rolled back or committed; reconcile decides with positive evidence (`DatabaseBehindAudit` if not provable) | the same idempotency key `ingest-<job_id>-<sha256[:16]>` replays; `ingest_job` returns the already committed result |
| After step 7 commit, before Phase 3 confirmation | C committed, `conf_state = 0` | replay or `reconcile()` completes the confirmation (T-006A) |
| After step 7, before return | C committed and confirmed | caller retries: replay returns the same `InputView` |

Orphans: part files and a published `F` whose commit never happened are harmless (no state references them) and are removed only by a later maintenance or purge task; T-008 itself removes its own part file on every error path it can reach. Different bytes for the same job after a crash: the first commit wins; the second raises `AlreadyIngested` and leaves the job unchanged. A storage failure (disk full, permission) raises `IngestStorageError` before step 7 and so can never leave a committed input without its file; the reverse (file without commit) is the harmless orphan above.

## 8. Security threat analysis

| # | Threat | Control | Residual |
|---|---|---|---|
| T1 | Path traversal or absolute path from a name or caller | no caller string forms a path; names are validated and dropped; guard with `lstat`, `dir_fd`, `O_NOFOLLOW`; job id and digest only | check-then-use race narrowed, not closed on Windows |
| T2 | Symlink, junction or hard-link planted in the workspace | guard rejects symlinks, reparse points and hard-linked staged files; workspace must be owner-private | an attacker who can write inside the workspace is out of scope (same as T-006A) |
| T3 | Oversized file or endless stream | cap enforced while streaming; hard ceilings | none beyond disk quota |
| T4 | Non-PDF renamed `.pdf` | magic and structure checks, probe; extension is never trusted | polyglot files that are valid PDFs |
| T5 | Parser denial of service (deep nesting, huge counts, loops) | object, depth and time limits; isolated subprocess killed on timeout | Windows has no memory rlimit in T-008 |
| T6 | Decompression bomb | the probe never decodes streams; T-009 must add its own limits | carried to T-009 |
| T7 | Active content (JavaScript, launch, embedded files) | rejected at the catalog and annotation level | content hidden in constructs not scanned (bounded scan) |
| T8 | Password leakage (logs, DB, WAL, audit, temp files, argv, env, exceptions, repr) | opaque secret object; stdin pipe; fixed error text; audit schema bans password-like names; canary scan test | Python cannot wipe immutable `str` copies made by a caller; a password typed into a chat channel (T-016) |
| T9 | Client name in a filename or error | no filename persisted; fixed error messages | the UI layer may show names in memory |
| T10 | Forged or edited input row (size, page count, hash) | commitment bound to the audit event; writers and reads fail closed | someone who can write both database and audit log (unkeyed chain; T-006A limitation) |
| T11 | INGESTED job with no input or a replaced file | `get_input` verification and `verify_staged_input` before extraction | a file replaced after verification and before use (TOCTOU between T-008 and T-009; T-009 re-verifies per run) |
| T12 | Audit growth by hostile uploads | rejections audited only for existing jobs; each append is O(log size) (T-004) | log growth remains an operational concern (rotation is a later task) |
| T13 | Partial state after crash or disk full | order in §7; staging before commit; commit atomic and audit-first | orphan files until purge |
| T14 | Prompt injection through document text | T-008 never reads or interprets text; output is facts only | none in T-008 |
| T15 | Cloud leakage | classification fixed at CLIENT_CONFIDENTIAL; no network code in T-008 | policy gate enforces later (T-017) |
| T16 | Approval or export bypass | T-008 adds no approval path and writes no APPROVED or EXPORTED state; AST boundary tests extended | none |

## 9. Test and acceptance criteria (proposed for the guide entry)

Acceptance criteria (each needs a named test):
1. Path traversal names, reserved Windows names, ADS names, overlong names, zero-byte files, oversize files, non-PDFs renamed `.pdf`, truncated PDFs and wrong or missing passwords are rejected with distinct typed errors, and a rejected input leaves the job in CREATED with no input row and no staged file.
2. Hash vectors: SHA-256 of known inputs (including the empty string vector, the `abc` vector and a multi-chunk input) matches; the staged file hash equals the recorded hash.
3. An artefact scan after a password job (database and WAL, audit log, captured logs, staged and scratch files, process arguments and environment, exception text, `repr` of all objects) finds no password canary and no original-filename canary.
4. RC4-128, AES-128 and AES-256 synthetic fixtures: correct password accepted, wrong password rejected; AES-256 without `cryptography` gives `UnsupportedEncryption`.
5. Each fault point of §7: no committed input without its file, no partial transition, retry converges, no duplicate row or audit event; T-006A reconcile still passes on the resulting store.
6. Tamper tests on `job_inputs` and the `inp` hash fail closed on write and read.
7. The probe timeout kills the child; hostile fixtures are rejected; the probe output is schema-checked.
8. Workspace guard tests (symlink, hard link, reparse-point simulation where possible, `..`, root inside a repo, modes).
9. No function accepts a path; no function writes outside `jobs/<job_id>/`; no function deletes outside that job's `scratch/`.
10. The boundary tests of T-006A still pass unchanged (no approval path; no worker, lock or thread code); a new test asserts `core/ingest` does not import `tests`, `eval` or any network module.
11. Whole suite, Ruff, format check, mypy (strict on `core`) and the secret scan pass on Python 3.11 and 3.13 and the `core-without-optional-deps` job.

R3 process: independent second-AI review of the new modules and of the `job_store.py` delta, with synthetic data only.

## 10. Known limitations and residuals of this design

- Linux only until T-020; the Windows containment is timeout-only and the path guard is best effort there.
- Orphan staged files persist until a purge task.
- The unkeyed audit chain and unauthenticated actor labels are inherited T-006A limitations.
- `get_input` and writer verification add to the O(total rows) per-write cost already accepted for T-006A.
- Passwords cannot be fully erased from Python memory.
- Active-content rejection may reject a rare legitimate statement; the owner can relax it later.
- Licences and hashes of the candidate dependencies are not reviewed here.

## 11. Exact owner decisions required

Proposed identifiers (not entries in docs/DECISIONS.md; the owner or architect may assign D-numbers). Each lists the recommended answer.

| ID | Decision | Recommended |
|---|---|---|
| OD-1 | Default and ceiling values for file size, pages, objects, depth, time, memory | 100 MiB / 300 pages defaults; 250 MiB / 1000 pages ceilings; values above are proposals, not measurements |
| OD-2 | Run the structural probe in an isolated subprocess; accept timeout-only containment on Windows until T-020 | yes |
| OD-3 | PDF reader for T-008 and whether it is core or an optional extra; this does not decide O-07 for T-009 | `pypdf==6.17.0`, pending licence text and hash review |
| OD-4 | Adopt `cryptography` for AES-256, or support only the pure-Python schemes | adopt, pending licence and hash review |
| OD-5 | How the input is recorded: Option A (extend the T-006A writer, atomic), B (separate events) or C (audit-only) | A, with an independent R3 review of the `job_store.py` delta |
| OD-5b | After T-008, keep `advance_stage(Stage.INGEST)` available outside tests, or require an input record | keep for the dummy pipeline; T-009 must call `get_input` and fail closed |
| OD-6 | Sensitivity stored in `job_inputs`, fixed to `client_confidential` | yes |
| OD-7 | No original filename persisted anywhere | yes |
| OD-8 | Workspace layout, modes, a new guard module, `guard_db_path` untouched | yes |
| OD-9 | Treat `jobs/<job_id>/` as scratch space for content-addressed staging before commit (otherwise an outbox task must come first) | yes |
| OD-10 | PDF only in T-008; reject active content rather than warn | yes |
| OD-11 | Password attempt limit and one attempt per call | 5 per job in memory; one per call |
| OD-12 | When the password is no longer in memory later, fail closed with `PasswordRequired` and consume no retry slot | yes |
| OD-13 | Retention and purge are a later task | yes |
| OD-14 | Audit rejected inputs (only for an existing job) | yes, with a fixed reason-code hash and no filename |
| OD-15 | Claim and `READY` status, and the independent reviewer for this R3 task | owner |

Before T-008 can be set `READY`: OD-1 to OD-15 decided; the T-008 section of docs/IMPLEMENTATION_TASK_GUIDE.md and docs/TASKS.md updated to the decided scope in one reviewed PR; the dependency records prepared in docs/MODELS.md; the migration version confirmed free. T-006B is independent and is not a prerequisite or a part of this work.
