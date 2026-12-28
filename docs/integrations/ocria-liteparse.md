# OCRia-nano-1.5 / LiteParse verification record (T-011 step 1)

Status: **documentation and interface verification only**. No adapter code, no model download, and no execution against the upstream runtime in this repository. T-010 is still in review and is not merged. T-011 adapter code must not start until T-010 is merged/claimed and the smoke tests in this record pass.

This is the separate verification PR required by T-011 step 1. It records what is publicly documented, what is not yet verified, and the exact facts the adapter must preserve.

## 1. Scope and optional status

- T-011 is optional. It must never block the base application, the core-only CI job, or any other task.
- The adapter is `core/ocr/adapters/liteparse_ocria.py`, behind an optional extra `articlaw[ocria]`.
- The adapter must be explicit: choose the OCRia backend, verify the effective backend, and fail closed on mismatch.
- OCR output is untrusted data. It is never executed, interpreted as instructions, used as a path/command, or trusted for money/amounts without normal review.
- Confidence from OCR is advisory only.

## 2. Observed versions and sizes

Observed 2026-12-28 from public documentation/package pages. No install or model pull was run for this record.

| Item | Observed value | Notes |
|---|---|---|
| Model package | `llamaindex/OCRia-nano`, package tag `v1.5.2` | 32M parameters, 55 MB total model weights; opt-in, not bundled with LiteParse. |
| OCRia-nano release family | 1.5.0 / 1.5.2 | 1.5.0 is the version pinned by LiteParse 2.23.0/2.23.4 per upstream notes; 1.5.2 is the newer package. |
| LiteParse | Python package `2.23.4` and `2.26.0` exist; docs state 2.23 and later run OCRia-nano-1.5 | Candidate verification pin: `liteparse==2.26.0` with OCRia-nano `v1.5.2`. The 2.23.4/1.5.0 pair is the older documented pair. Exact pair compatibility must be smoke-tested; do not assume it. |
| Model download size | about 60 MB of models, plus ONNX Runtime | `lit models pull ocria-nano` is the explicit pull step; it verifies pinned sha256 values. |
| Speed claim | over 26 pages/second on a 16-vCPU machine | Upstream claim, not measured here. |
| Benchmark claims | 63.1 ParseBench-2, 78.3 OmniParseBench | Upstream claims, not reproduced here. |

## 3. Install and first-use commands

The only supported first-use path is an explicit pull, never startup/import/first-use automatic download.

CLI:

```bash
python -m pip install "liteparse==2.26.0"
lit models pull ocria-nano
lit parse scan.pdf --format json -o output.json
lit parse scan.pdf --ocr-backend ocria-nano
lit parse scan.pdf --ocr-backend tesseract   # one-run escape hatch
lit models list
lit models rm ocria-nano
```

Python:

```python
from liteparse import LiteParse, models

models.pull("ocria-nano")  # explicit, once; prints/updates licence notice
parser = LiteParse(
    ocr_enabled=True,
    ocr_backend="ocria-nano",
    output_format="json",
)
result = parser.parse("scan.pdf")
text = result.text
pages = result.total_pages
```

The Python README documents `LiteParse(ocr_enabled=..., ocr_language=..., ocr_server_url=..., ocr_backend=..., tessdata_path=..., max_pages=..., target_pages=...)` and `parse(path_or_bytes)`. OCRia is the default OCR backend once pulled; `ocr_language` is ignored by OCRia because it detects scripts per line. OCRia renders at 250 dpi unless `dpi` is set (Tesseract uses 150).

Adapter rules:

- Select the backend explicitly; do not rely on a default.
- After construction/parsing, verify the effective backend is OCRia before using OCR text.
- If the effective backend differs, raise a typed failure; never return Tesseract text as OCRia text.
- No shell invocation. No model download at import, startup, or first use. The pull is an explicit install/audit step.
- An install command must show the licence notice, ask for confirmation, and write an audit event with version/hashes.

## 4. Output facts observed

LiteParse can return text, Markdown, or JSON. The JSON/parser result is the adapter's input.

Observed/README facts:

- `result.text` contains the extracted text; `result.total_pages` is the page count.
- JSON output contains text items and per-line/word bounding boxes with OCR confidence.
- `--extract-blocks` adds layout blocks (heading, paragraph, table, figure, etc.) with boxes and links to text items.
- Tables can be Markdown tables or HTML with `colspan`/`rowspan`; headers/footers are removed from Markdown by default unless `--keep-headers-footers`.
- OCRia merges OCR text with the PDF text layer and runs LayoutNet for tables/layout/reading order.

Gap recorded: the exact JSON schema (field names, box coordinate system/units, page mapping, confidence types) has not been captured in this repository. The adapter must capture and pin the schema from the exact LiteParse/model pair before code; do not assume MS §8.2 names. The smoke test must assert the actual schema and fail closed if it changes.

## 5. Licence and reading

- LiteParse: Apache-2.0.
- ONNX Runtime: MIT.
- OCRia-nano weights: modified OpenRAIL-M / AI Pubs Open RAIL-M license, separate from LiteParse. Full text: `https://huggingface.co/llamaindex/OCRia-nano/blob/main/LICENSE`.
- Practical scope recorded from the model card/license: free for research and personal use; commercial use allowed for organizations under $2M annual revenue and under $2M total funding; a commercial license is needed above those thresholds and for use in a competing document parsing/OCR/extraction product or service, whatever the size.
- The owner must read the shipped LICENSE before first use and record the decision. This repository does not commit weights or model caches.
- No model download at startup, import, or first use; the pull is explicit and audited.
- The adapter must keep LiteParse's Apache-2.0 notice and the model license's required notices; the optional extra must document the dependency and its license.

## 6. Verification gaps to close before adapter code

1. Install the exact candidate pair in a clean environment and smoke-test a synthetic PDF/page with OCRia enabled, Tesseract disabled, and a known text marker. Record the effective backend and version.
2. Capture the exact JSON schema from that pair: field names, page/box structure, coordinate system/units, confidence type, and whether text/boxes are merged with the PDF text layer.
3. Test a backend mismatch (e.g. Tesseract effective, OCRia requested) and a missing model: typed failure, no partial result, no fallback.
4. Test with the network blocked after the explicit pull, and prove import/startup does not touch the network or download models.
5. Measure pages/second and peak memory on the target Windows laptop; record the benchmark script and inputs.
6. Verify the install command shows the licence notice, asks for confirmation, and writes an audit event with version/hashes.
7. Test malformed JSON, empty result, timeout, crash, and missing model with the T-010 runner/failure rules: page UNUSABLE, job EXTRACTED -> FAILED, typed reason/install hint, no NEEDS_REVIEW, no partial page/payload.
8. Test OCR text as untrusted data: no execution/interpretation as instructions, no path/command use.

The adapter implementation must not begin until the owner/architect sets T-011 ready/claimed and T-010 is merged or otherwise available in a stable base.

## 7. Acceptance mapping for step 1

- [x] Verification document exists at `docs/integrations/ocria-liteparse.md` (this file).
- [ ] Document reviewed by the owner/architect before adapter code.
- [ ] Exact version pair and JSON schema captured by smoke test (gap above).
- [ ] Adapter code not started; T-011 row remains ready/claimed by the owner/architect before the adapter PR.

## 8. Sources

- `https://developers.llamaindex.ai/liteparse/guides/ocria-nano`
- `https://huggingface.co/llamaindex/OCRia-nano`
- `https://huggingface.co/llamaindex/OCRia-nano/blob/main/LICENSE`
- `https://github.com/run-llama/liteparse`
- `https://pypi.org/project/liteparse/`
- `https://pypi.org/project/liteparse/2.23.4/`
- `https://github.com/run-llama/liteparse/releases`

Accessed 2026-12-28. These are documentary sources; no upstream runtime was executed for this record.