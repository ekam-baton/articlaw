# Dependency, model and runtime register

Every dependency, model and external runtime used or evaluated is recorded here before adoption: name, version, licence, source, hash, role, optional or core, and who approved it. Licence text must be read, not assumed. Entries marked "Adopted" are in use; all other entries are **candidates, not adopted**, and nothing else here has been installed or tested (12 Dec 2026).

| Item | Kind | Role | Optional? | Licence (as reported; verify) | Pinned version / hash | Status |
|---|---|---|---|---|---|---|
| LiteParse (`liteparse`, run-llama) | Python package | Document parser; OCR host for OCRia | Optional (`articlaw[ocria]`) | Apache-2.0 (secondary source) | not pinned | Candidate. Verification doc required (T-011). |
| OCRia-nano-1.5 | Model weights (ONNX) | CPU OCR and layout/table recognition | Optional | Modified Open RAIL-M with commercial thresholds and a competing-product clause (secondary source) | not pinned | Candidate. Owner must read the shipped licence (O-02). Weights are never committed. |
| ONNX Runtime | Library | Runs OCRia models | Optional (via LiteParse) | MIT (secondary source) | not pinned | Candidate. |
| bitnet.cpp (microsoft/BitNet) | External runtime (C++/Python) | Local CPU LLM inference | Optional, external | MIT (README) | not pinned (commit TBD) | Candidate. Spike required (T-018). Never vendored. |
| BitNet-b1.58-2B-4T GGUF | Model weights | Optional local LLM | Optional | To verify | not pinned | Candidate. Never committed. |
| pdfplumber / pdfminer.six, pypdfium2, pypdf | Python packages | Native PDF text extraction | Core (one chosen) | Believed permissive; verify | not pinned | Candidates for T-009 (O-07); see D-046. Owner approval pending; not adopted. |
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
| pypdf (T-007 use) | Python package | Reads fixture PDFs back in tests: text layer, images, decryption (T-007) | Optional, `articlaw[eval]` | BSD-3-Clause (package metadata) | `==6.17.0` until 27 Dec 2026, now the core pin `==7.4.2` below (full suite unchanged); RC4 decryption verified without the `cryptography` extra; hash lock pending | Adopted for tests only (T-007). Not an adoption decision for T-009 (O-07). |
| pypdf (T-008 candidate) | Python package | Structural probe and password authentication for PDF ingestion (T-008 design, OD-3) | Core (owner disposition 26 Dec 2026; in `pyproject.toml` on the T-008 branch) | BSD-3-Clause. Tagged `LICENSE` begins "Copyright (c) 2006-2008, Mathieu Fenniak" with the standard source and binary redistribution conditions and the no-endorsement condition. Sources: <https://github.com/py-pdf/pypdf/blob/7.4.2/LICENSE> | Candidate `==7.4.2`. Wheel `pypdf-7.4.2-py3-none-any.whl` SHA-256 `50c057d2928b337757944aff50d9da4f72666381f9f94f3684f490f1380bd3f7`; sdist `pypdf-7.4.2.tar.gz` SHA-256 `f1051628b0743fbbb547b7d2a2cfac8a66dafd038605502b8a0f5fd815ce9f59`. Source: <https://pypi.org/project/pypdf/7.4.2/> | Adopted on the T-008 branch after the dependency gate (27 Dec 2026); takes effect when the owner merges. Evidence supplied by an independent reviewer and the owner on 26 Dec 2026 (verified there against PyPI and the tagged GitHub files); the preparer could not open these pages in the session and has not re-checked them. Reported to support Python 3.11+ and to include fixes for memory-exhaustion issues in earlier releases (advisory <https://github.com/advisories/GHSA-vxwm-8m4v-3m2w>). The existing `eval` pin `==6.17.0` and the T-008 design evidence (library caps, strict mode, recursion; Q2 and F17) are at 6.17.0: those tests must be rerun at 7.4.2 and the two pins reconciled before adoption. |
| cryptography (T-008 candidate) | Python package (compiled, wheels) | AES-256 decryption for PDF ingestion (T-008 design, OD-4) | Core (owner disposition 26 Dec 2026; in `pyproject.toml` on the T-008 branch) | Apache-2.0 OR BSD-3-Clause. Tagged `LICENSE` says the software is available under either `LICENSE.APACHE` or `LICENSE.BSD` (contributions under both). `LICENSE.APACHE` begins "Apache License, Version 2.0, January 2004"; `LICENSE.BSD` begins "Copyright (c) Individual contributors. All rights reserved." Sources: <https://github.com/pyca/cryptography/blob/51.0.1/LICENSE>, <https://github.com/pyca/cryptography/blob/51.0.1/LICENSE.APACHE>, <https://github.com/pyca/cryptography/blob/51.0.1/LICENSE.BSD> | Candidate `==51.0.1`. Windows x64 wheel `cryptography-51.0.1-cp311-abi3-win_amd64.whl` (tagged for CPython 3.11 and later) SHA-256 `4cff43c6fde29acf0466adca952a9be5832e08fc4486d2e2bc500578b15c4854`; sdist `cryptography-51.0.1.tar.gz` SHA-256 `1f763c5bcb70bd3edcf94ba085ea576de3e1f8ca77703b7c06838a67762d7483`. Other platform wheels not recorded. Source: <https://pypi.org/project/cryptography/51.0.1/> | Adopted on the T-008 branch after the dependency gate (27 Dec 2026); takes effect when the owner merges. Evidence supplied by an independent reviewer and the owner on 26 Dec 2026 (verified there against PyPI and the tagged GitHub files); the preparer could not open these pages in the session and has not re-checked them. Requires `cffi>=2.0.0` for this project's Python versions. The sandbox has 50.0.1 installed, so 51.0.1 is untested here. |
| cffi (T-008 candidate, transitive of cryptography) | Python package (compiled, wheels) | Required by `cryptography` | Core (transitive) | MIT-0 (MIT No Attribution). Tagged `LICENSE` begins "Except when otherwise stated…" and identifies "MIT No Attribution". Sources: <https://github.com/python-cffi/cffi/blob/v2.1.1/LICENSE> | Candidate `==2.1.1`. Windows x64 CPython 3.11 wheel `cffi-2.1.1-cp311-cp311-win_amd64.whl` SHA-256 `42f6930c31dc7f50732c9ae793c2786c7b6b044195967bbdde40bb9be81c4cc0`; CPython 3.13 wheel `cffi-2.1.1-cp313-cp313-win_amd64.whl` SHA-256 `1aa5645c30469b09530c4ebca77ebf8f17618293c58f8549cb1a543a50236e7d`; sdist `cffi-2.1.1.tar.gz` SHA-256 `dd31f52ea1086513bb9df30f8fcee9b8918323ae067a3d5b78bc826a000712be`. Source: <https://pypi.org/project/cffi/2.1.1/> | Adopted on the T-008 branch after the dependency gate (27 Dec 2026); takes effect when the owner merges. Evidence supplied by an independent reviewer and the owner on 26 Dec 2026 (verified there against PyPI and the tagged GitHub files); the preparer could not open these pages in the session and has not re-checked them. Its tagged `pyproject.toml` declares `pycparser; implementation_name != 'PyPy'` with no version specifier (<https://github.com/python-cffi/cffi/blob/v2.1.1/pyproject.toml>), so cffi does not pin `pycparser`. |
| pycparser (T-008 candidate, transitive of cffi) | Python package (pure Python) | Required by `cffi` on CPython | Core (transitive) | BSD-3-Clause. Source: <https://github.com/eliben/pycparser/blob/release_v3.12/LICENSE> | Candidate `==3.12`. Wheel `pycparser-3.12-py3-none-any.whl` SHA-256 `a076f3f489b39b43ed13563a1dafe42447445bec2e294154ec5c57fcdda4c85e`; sdist `pycparser-3.12.tar.gz` SHA-256 `f03387877eab82ce01bbdfd0ba7252ee55a90b1c708d5129e2ce915475cf1db6`. Source: <https://pypi.org/project/pycparser/3.12/> | Adopted on the T-008 branch after the dependency gate (27 Dec 2026); takes effect when the owner merges. Evidence supplied by an independent reviewer and the owner on 26 Dec 2026 (verified there against PyPI and the tagged GitHub files); the preparer could not open these pages in the session and has not re-checked them. cffi does not pin this version; as of 26 Dec 2026, 3.12 is reported as the latest release compatible with Python >=3.11, and an unconstrained install can resolve differently as the index changes, so T-008 must pin it explicitly. |
| Hypothesis | Dev dependency (optional) | Property-based tests | Optional, dev only | MPL-2.0 (secondary source; verify) | not pinned, not installed | Candidate, NOT adopted. `tests/unit/test_money.py` skips its Hypothesis test when absent; seeded random property tests run instead. |

Transitive packages of the `eval` extra (et-xmlfile, charset-normalizer) are not pinned separately yet; a hash-locked requirements file is a follow-up.

T-008 candidate review status (26 Dec 2026): the four T-008 candidate rows above record package metadata, file names, published checksums and licence text that an independent reviewer and the owner verified against PyPI and the tagged GitHub files. The preparer could not open those pages in the session and has not re-checked them, so hashes and licence text are reviewer-verified, not preparer-verified. These records are evidence only and none of the rows is an approval. They do NOT replace the adoption conditions: rerun the T-008 design's version-specific PDF tests (docs/design/T-008-ingestion-design.md, Q2 and F17, recorded at pypdf 6.17.0) at the chosen versions; reconcile the `eval` pin of `pypdf` (`==6.17.0`) with the T-008 candidate; pin `cryptography`, `cffi` and `pycparser` explicitly; and decide the hash-locking approach (a hash-locked requirements file is still a follow-up). Adoption is a separate owner decision and part of the T-008 implementation, not of this record.

### T-008 Linux x86_64 artefacts (verified 26 Dec 2026)

Downloaded with `pip download --only-binary=:all: --no-deps` on Ubuntu 24.04 (glibc 2.39) and checked by hashing the downloaded bytes against PyPI's JSON API (`https://pypi.org/pypi/<name>/<version>/json`). All downloads matched, and so did every Windows, `py3-none-any` and sdist hash recorded in the rows above. PyPI listed no vulnerabilities and no yanked file for the four versions on that date. `pypdf` and `pycparser` use the `py3-none-any` wheels already recorded.

| Item | File | SHA-256 | Python | Direct source |
|---|---|---|---|---|
| cryptography 51.0.1 | `cryptography-51.0.1-cp311-abi3-manylinux_2_34_x86_64.whl` | `17805e0fa1d90997b0841d4091e7f96b333af9ad5807f6dfee3ea2e630f5ed54` | CPython 3.11 and 3.13 (one abi3 wheel; there is no cp313-specific file) | <https://files.pythonhosted.org/packages/fa/c2/26ca25185c0c1c42b6fbb1ec514c6fdf139be1d791c9071fd36d88987503/cryptography-51.0.1-cp311-abi3-manylinux_2_34_x86_64.whl> |
| cffi 2.1.1 | `cffi-2.1.1-cp313-cp313-manylinux2014_x86_64.manylinux_2_17_x86_64.whl` | `a931079504ecc49efed7744c476a5c343a92fabf66dec2db95edb1b2fdc770e2` | CPython 3.13 | <https://files.pythonhosted.org/packages/95/95/86342356ff5953b3fb06f7ef7c5bee212d45e770abc7218d451b9148313c/cffi-2.1.1-cp313-cp313-manylinux2014_x86_64.manylinux_2_17_x86_64.whl> |
| cffi 2.1.1 | `cffi-2.1.1-cp311-cp311-manylinux2014_x86_64.manylinux_2_17_x86_64.whl` | `34e261f78cb6ceaaa36f42f2613f4380d94d9c759a9c73c769ee6e0247364632` | CPython 3.11 (CI) | <https://files.pythonhosted.org/packages/f7/a4/4399daaf8f7dfee9d7c3327fdb0426ee041cc63edc358b93911ceb2bfc7a/cffi-2.1.1-cp311-cp311-manylinux2014_x86_64.manylinux_2_17_x86_64.whl> |

Hosts with glibc older than 2.34 would select a different `cryptography` wheel, whose hash is not recorded here.

## T-008 dependency gate (run 27 Dec 2026)

**Result: PASS.** No behaviour the T-008 design relies on differs between pypdf 6.17.0 and 7.4.2. This is evidence for the owner and the independent reviewer, not a production validation. Linux x86_64 only.

**Environment.** Ubuntu 24.04, glibc 2.39, CPython 3.13.18 and 3.11.18, fresh virtual environments, pip offline from the hash-verified wheels: `pypdf==7.4.2`, `cryptography==51.0.1`, `cffi==2.1.1`, `pycparser==3.12` (`pip check`: no broken requirements). A control environment used `pypdf==6.17.0` from PyPI with the other three unchanged.

**Commands.**

```
pip download --only-binary=:all: --no-deps --python-version 3.13 --implementation cp \
  --platform manylinux_2_34_x86_64 --platform manylinux_2_28_x86_64 \
  --platform manylinux2014_x86_64 --platform manylinux_2_17_x86_64 \
  -d WHEELS cryptography==51.0.1 cffi==2.1.1 pypdf==7.4.2 pycparser==3.12   # and 3.11
python3.13 -m venv V && V/bin/python -I -m pip install --no-index --find-links WHEELS \
  --require-hashes -r REQ                                                  # and python3.11
V/bin/python -I scripts/t008_dependency_gate.py                            # 7.4.2 and control
```

The design's samples were partly built with `pikepdf`, which is not a dependency. The gate builds its own with `tests/support/hostile_pdf.py` (standard library), so byte sizes differ from the design's.

**Results at 7.4.2 (3.11 and 3.13 output identical apart from the version line).**

| Check | Observed |
|---|---|
| F13 RC4-40 (V1 R2), RC4-128 (V2 R3), AES-128 (V4 R4), AES-256-R5 (V5 R5), AES-256 (V5 R6) | correct user password returns 1, page count and an encrypted `/Title` read; wrong returns 0; no password raises `FileNotDecryptedError` |
| F13 with `cryptography` import blocked | RC4 works; AES-128 authentication plus reading raises `DependencyError`; AES-256-R5 right password raises `DependencyError` (wrong password still returns 0); AES-256 R6 raises `DependencyError` for right, wrong and none |
| F15 object stream and `#53` escape | raw bytes hide the action; pypdf reports `/JavaScript` |
| F16 streams decoded on the compressed sample | only `/XRef`, `/XRef`, `/ObjStm` |
| F17 caps | `ZLIB_MAX_OUTPUT_LENGTH` and the other decoder caps are 75 000 000; a 200 MiB Flate `/ObjStm` bomb raises `LimitReachedError` |
| F17 broken `startxref` | `strict=False` silently rebuilds (two WARNING records); `strict=True` raises `PdfReadError("Broken xref table")` |
| F17 nesting | at recursion limit 1000: depth 100 parses, 1000 and 100 000 raise `PdfReadError`; at 200: 33 parses, 100 raises |
| Q2 clean classic and compressed files, `strict=True` | open with no WARNING records |
| Q2 `/Size` that lies | accepted by the library |

**Differences from 6.17.0 (control run).** Two, both message text with the same exception class: the recursion rejection says "Error reading PDF file." instead of wrapping `RecursionError`, and a 70 MiB under-cap garbage object stream fails with a different `PdfReadError` message.

**Differences from the design's recorded observations (same in both versions).**
1. F13 says AES-128 decrypts without `cryptography`. It does not when an encrypted string or stream is read. No effect on the plan, since `cryptography` is adopted; the design's "pure-Python schemes only" alternative was narrower than stated.
2. F13's `2` for a correct password came from using one password as user and owner; a distinct user password returns `1`.
3. A self-referencing object-stream `/Extends` is **accepted** by pypdf. The Q9 rule that such a chain is `InspectionIncomplete` must be enforced by the probe itself.
4. The library does not enforce the design depth of 32 (100 levels parse). The probe must count depth itself.

**Licences.** The `LICENSE` files inside the installed wheels match the rows above (not a legal review).

**The `eval` pin.** Move `pypdf` in `articlaw[eval]` from 6.17.0 to 7.4.2 by making it a core dependency and removing the `eval` line, so there is one pin. The full suite on 3.13 gave 1107 passed, 1 skipped both before and after the change, including the T-007 fixture tests.

**Hash-locking recommendation.** Keep exact `==` pins in `pyproject.toml` and add `requirements/runtime.lock` with SHA-256 hashes for the four runtime packages only, wheels only (`pip install --require-hashes --only-binary=:all: -r requirements/runtime.lock`, then `pip install --no-deps -e .`). Covered and checked: Linux x86_64 installs on 3.11 and 3.13; Windows x64 resolution on 3.11 and 3.13 (resolution only, nothing ran on Windows). Not covered: macOS, ARM, musl, glibc older than 2.34, and dev and `eval` tools (a separate follow-up). CI does not use the lock file yet; wiring it in changes `.github/workflows/ci.yml` and is left to the owner.

## T-009 PDF dependency decision (27 Dec 2026)

**Status: OPEN (D-046); not adopted.** The candidate pair `pdfminer.six==20260107` and `charset-normalizer==3.5.3` is recorded in docs/design/T-009-native-pdf-design.md with licences, pins, wheel hashes and the dependency-gate evidence. `cryptography==51.0.1`, `cffi==2.1.1` and `pycparser==3.12` are reused as in the T-008 gate. Owner approval is required before any `pyproject.toml` change. If approved, `charset-normalizer` should be added as an explicit runtime pin or kept transitive, with that decision recorded in D-046; the local-first dependency change and real extraction tests in CI follow. `pyproject.toml` still has no PDF extraction dependency.

**Rules: pin exact versions and (for models/runtimes) SHA-256; record where each came from; no auto-updates; note any licence condition that affects internal use, distribution or a future product.
