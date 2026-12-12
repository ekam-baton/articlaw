# Dependency, model and runtime register

Every dependency, model and external runtime used or evaluated is recorded here before adoption: name, version, licence, source, hash, role, optional or core, and who approved it. Licence text must be read, not assumed. Entries below are **candidates, not adopted**, and nothing here has been installed or tested (12 Dec 2026).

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

Rules: pin exact versions and (for models/runtimes) SHA-256; record where each came from; no auto-updates; note any licence condition that affects internal use, distribution or a future product.
