# Synthetic bank statement fixtures (T-007)

Every file here is **SYNTHETIC — NOT A REAL BANK STATEMENT**. Bank names are fictional, identifiers
are obviously fake (`SYN-ACC-…-FAKE`, `IFSC: NOT-APPLICABLE-SYNTHETIC`), and there are no logos, no
real people, no real PAN/Aadhaar/IFSC. Never put real or redacted-real material in this folder;
private evaluation data belongs in the git-ignored `eval/private/`.

**Documented test password** for the encrypted fixture: `synthetic-test-only`. It protects nothing
real and is the only password that may ever appear in this repository.

| Statement | Layout | Seed | Files |
|---|---|---|---|
| `layout_a_001` | A: grid table, Withdrawal/Deposit/Balance, Indian digit grouping, `dd/mm/yyyy` | 7001 | `.digital.pdf`, `.scanned.pdf` (skew + noise), `.truth.json`, `.truth.xlsx` |
| `layout_b_001` | B: summary box, wrapped particulars, Credit before Debit, western grouping, `dd-Mon-yyyy` | 7002 | `.digital.pdf`, `.scanned.pdf` (skew), `.truth.json`, `.truth.xlsx` |
| `layout_a_protected_001` | A | 7003 | `.protected.pdf` (RC4-128, user password above), `.truth.json`, `.truth.xlsx` |

Ground truth (`*.truth.json`) holds opening and closing balance, totals, and per row the date,
description, reference, debit, credit and running balance. Money is a decimal string, never a
float; the XLSX stores amounts as text cells for the same reason. Regenerate with:

    python -m eval.synthetic_bank --out eval/fixtures/synthetic_bank

(needs the optional `eval` extra: `pip install -e ".[eval]"`). The ground truth is byte-for-byte
deterministic for a seed. PDFs and XLSX files are only tested by content (XLSX zip entries carry the build time),
because library versions may change their bytes. `MANIFEST.json` records hashes of the
deterministic JSON only.
