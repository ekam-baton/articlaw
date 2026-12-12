# Architectural decisions

Status values: **ACCEPTED** (confirmed by the owner), **PROPOSED** (introduced in the 12 Dec 2026 documentation revision; becomes ACCEPTED when the owner merges that PR or marks it), **OPEN** (needs an owner decision), **SUPERSEDED**. Add decisions at the end; never rewrite history, supersede instead. Specification references are "MS §n".

| ID | Status | Decision | Reason |
|---|---|---|---|
| D-001 | ACCEPTED | Local-first processing. Cloud is a controlled option, denied by default for CLIENT_CONFIDENTIAL data; permitted only after redaction preview and explicit per-job approval, audited. | Client confidentiality; ICAI and data-protection duties. |
| D-002 | ACCEPTED | Internal CA-office tool first, with modular boundaries that leave a path to a product. | Avoid premature SaaS complexity. |
| D-003 | ACCEPTED | Public GitHub repository during the build; synthetic data only; reconsider visibility before any real-data pilot. | Only free tools are affordable; public history cannot be recalled. |
| D-004 | ACCEPTED | Layered modular monolith in Python; deterministic processing; no microservices, Kubernetes, agent frameworks or GPU server without measured need. | Small team, 8 GB CPU-only target. |
| D-005 | ACCEPTED | Every row/item is reviewed before export in v1; export is blocked until review and blockers are resolved. | Professional accountability. |
| D-006 | ACCEPTED | Telegram is a v1 optional intake channel, owner user ID only, one bot per machine, never an approval path. | Owner workflow; limit attack surface. |
| D-007 | ACCEPTED | W1 Excel has six columns only: date, narration, reference, debit, credit, balance. | Owner requirement. |
| D-008 | ACCEPTED | Tamper-evident, hash-chained audit log; head hash stored off-machine periodically. | Hash chain alone cannot prove tail deletion. |
| D-009 | ACCEPTED | Workflow order: W1; then W5 and W6; then W3, W2, W4; then W7 and utilities; due-date calendar after the seven. | Value and dependency order. |
| D-010 | PROPOSED | OCRia-nano-1.5 via LiteParse is an optional OCR adapter behind an `OcrEngine` interface; never a prerequisite. | CPU-only OCR fits the target machine; avoids lock-in and licence risk. See MS §8. |
| D-011 | PROPOSED | Microsoft BitNet.cpp is an optional local `LlmProvider`; the interface (loopback server or controlled subprocess) is chosen by a verification spike on the pinned commit, not assumed. | Upstream server mode is documented only by third parties; a 2.4B 1.58-bit model may not be good enough (O-05). See MS §9. |
| D-012 | PROPOSED | No model weights, runtime source, git submodules or vendored runtimes in the repository. Runtimes and models live in pinned folders outside it, with recorded SHA-256 hashes. No automatic installs, updates or downloads. | Licences, repo size, supply-chain control, public repository. |
| D-013 | PROPOSED | A provider counts as LOCAL only if its endpoint is loopback or a local process. A LOCAL label on a non-loopback endpoint is refused. | Prevents "local" settings quietly pointing at the cloud. |
| D-014 | PROPOSED | One implementing agent per task; a second AI only reviews diffs; risk tiers R1 to R3 decide review depth; the owner merges everything. | Conserves free usage limits; avoids conflicting rewrites. See MS §15. |
| D-015 | PROPOSED | Shared ledger files (PROJECT_STATUS.md, TASKS.md, CHANGELOG.md, DECISIONS.md) are updated only in the last commit of a task PR when no other implementation PR is open, otherwise by the owner after merge. Each agent writes only its own handoff file. | Avoids concurrent edits to shared files. |
| D-016 | PROPOSED | Each verification rule declares `overridable`. Non-overridable BLOCKERs (audit-chain failure, hash mismatch, policy denial, unextracted pages, broken balance chain on OCR pages) can only be fixed. Overridable BLOCKERs need a typed reason and an audit entry. | Resolves v3.0 wording that differed between sections. Owner to confirm per rule (O-08). |
| D-017 | OPEN | Repository licence. `LICENSE` is currently The Unlicense (public-domain dedication). Owner must decide deliberately: keep it knowingly, or replace it, before more code is published. Not changed by the documentation revision. | A public-domain dedication lets anyone use the code commercially without conditions and cannot be revoked for copies already taken. Interacts with product ambitions and with the OCRia weights licence (O-02). Take advice if productising. |
| D-018 | PROPOSED | The audit log is an append-only file (JSON Lines, fsync on append) separate from the job database. T-004's brief may revise the storage detail. | Database corruption or migration must not damage the audit trail. |
| D-019 | PROPOSED | Articlaw sets the OCR backend explicitly and verifies the effective backend; a mismatch is an error. | Upstream documentation says OCRia becomes LiteParse's default once pulled, which would otherwise change behaviour silently. |
| D-020 | PROPOSED | Telegram intake is built after the local pipeline (T-016), not at the end of the project and not before review/export exist. | v3.0 required Telegram in v1 but its roadmap omitted it. |
| D-021 | PROPOSED | A deterministic synthetic fixture generator (T-007) precedes the bank-statement parser. | "Synthetic Dataset 01" was referenced as provided but does not exist in the repository. |
| D-022 | PROPOSED | Narration and other document text is written to Excel as plain strings; cells starting with `=`, `+`, `-` or `@` must never become formulas. | Documents are untrusted input; spreadsheet formula injection. |

## Open questions

See MS §19 (O-01 to O-12) for the current list: licence (O-01), OCRia weights licence (O-02), baseline OCR engine (O-03), BitNet interface and usefulness (O-04, O-05), Windows toolchain (O-06), PDF library (O-07), BLOCKER overrides (O-08), free-tier limits (O-09), repository protections (O-10), retention and backups (O-11), network behaviour of LiteParse (O-12).
