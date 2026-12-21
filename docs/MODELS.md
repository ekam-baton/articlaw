# Dependency, model and runtime register

Every dependency, model and external runtime used or evaluated is recorded here before adoption: name, version, licence, source, hash, role, optional or core, and who approved it. Licence text must be read, not assumed. Entries marked "Adopted" are in use; all other entries are **candidates, not adopted**, and nothing else here has been installed or tested (12 Dec 2026).

| Item | Kind | Role | Optional? | Licence (as reported; verify) | Pinned version / hash | Status |
|---|---|---|---|---|---|---|
| LiteParse (`liteparse`, run-llama) | Python package | Document parser; OCR host for OCRia | Optional (`articlaw[ocria]`) | Apache-2.0 (secondary source) | not pinned | Candidate. Verification doc required (T-011). |
| OCRia-nano-1.5 | Model weights (ONNX) | CPU OCR and layout/table recognition | Optional | Modified Open RAIL-M with commercial thresholds and a competing-product clause (secondary source) | not pinned | Candidate. Owner must read the shipped licence (O-02). Weights are never committed. |
| ONNX Runtime | Library | Runs OCRia models | Optional (via LiteParse) | MIT (secondary source) | not pinned | Candidate. |
| bitnet.cpp (microsoft/BitNet) | External runtime (C++/Python) | Local CPU LLM inference | Optional, external | MIT (README) | not pinned (commit TBD) | Candidate. Spike required (T-018). Never vendored. |
| BitNet-b1.58-2B-4T GGUF | Model weights | Optional local LLM | Optional | To verify | not pinned | Candidate. Never committed. |
| pdfplumber / pdfminer.six, pypdfium2, pypdf | Python packages | Native PDF text extraction | Core (one chosen) | Believed permissive; verify | not pinned | Candidates for T-009 (O-07). |
| Ghostscript, PyMuPDF | Libraries | PDF rendering/compression | — | AGPL-related concerns flagged in the v3.0 review | — | Avoid unless licence reviewed; keep behind interfaces (U1). |
| openpyxl (or similar) | Python package | Excel writing | Core | To verify | not pinned | Candidate for T-014. |
| Telegram client library | Python package | Bot intake | Optional | To verify (licences differ between libraries) | not pinned | Candidate for T-016. |
| pytest | Dev dependency | Test runner | Dev only | MIT (to verify at release) | `==9.1.1` (hash lock pending) | Adopted in T-001. |
| mypy | Dev dependency | Type checking of `core/` (strict) | Dev only | MIT (to verify at release) | `==2.3.1` (hash lock pending) | Adopted in T-001. |
| ruff | Dev dependency | Lint and format | Dev only | MIT (to verify at release) | `==0.16.9` (hash lock pending) | Adopted in T-001. |
| setuptools | Build backend | Builds the `articlaw` package | Build only | MIT (to verify at release) | `>=68` (floor, not an exact pin) | Adopted in T-001. |
| actions/checkout, actions/setup-python | GitHub Actions | CI | CI only | MIT (to verify) | tags `v4`, `v5` (not commit SHAs) | Adopted in T-001; pin to SHAs when network allows. |
| reportlab | Python package (evaluation only) | Builds synthetic digital PDFs, including RC4-128 encryption (T-007) | Optional, `articlaw[eval]` | BSD (package metadata: BSD licence, `license.txt`; read before any wider use) | `==5.0.1`, APIs used (`Canvas`, `pdfencrypt.StandardEncryption`) verified on this version; hash lock pending | Adopted for fixtures only (T-007). Not a runtime dependency. |
| Pillow | Python package (evaluation only) | Rasterises layouts to grayscale images and writes JPEG for scanned fixtures (T-007) | Optional, `articlaw[eval]` | MIT-CMU (package metadata; read before any wider use) | `==13.0.0` (the only 13.x release on the index CI uses; APIs verified locally on 13.0.0.post1); hash lock pending | Adopted for fixtures only (T-007). |
| openpyxl | Python package (evaluation only) | Writes ground-truth XLSX (T-007) | Optional, `articlaw[eval]` | MIT (package metadata); also the candidate for T-014 | `==3.1.5`; hash lock pending | Adopted for fixtures only (T-007). T-014 must decide separately. |
| pypdf | Python package (evaluation only) | Reads fixture PDFs back in tests: text layer, images, decryption (T-007) | Optional, `articlaw[eval]` | BSD-3-Clause (package metadata) | `==6.17.0`; RC4 decryption verified without the `cryptography` extra; hash lock pending | Adopted for tests only (T-007). Not an adoption decision for T-009 (O-07). |
| Hypothesis | Dev dependency (optional) | Property-based tests | Optional, dev only | MPL-2.0 (secondary source; verify) | not pinned, not installed | Candidate, NOT adopted. `tests/unit/test_money.py` skips its Hypothesis test when absent; seeded random property tests run instead. |

Transitive packages of the `eval` extra (et-xmlfile, charset-normalizer) are not pinned separately yet; a hash-locked requirements file is a follow-up.

Rules: pin exact versions and (for models/runtimes) SHA-256; record where each came from; no auto-updates; note any licence condition that affects internal use, distribution or a future product.
