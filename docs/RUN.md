# Run Articlaw (bank statement PDF to Excel)

**Synthetic statements only.** This build has not had its independent review. Do not use client files.

Needs Python 3.11 or newer on the computer that holds the statement.

```
git clone https://github.com/ekam-baton/articlaw
cd articlaw
git checkout task/T-014-runnable-harness
python -m pip install -e ".[eval]"
python -m eval.synthetic_bank --out ../articlaw-demo
python tools/articlaw.py ../articlaw-demo/layout_a_001.digital.pdf
```

Open the printed address in a browser **on the same computer**. Compare each row with the statement,
tick it, and press "Approve and export to Excel". The `.xlsx` and its manifest appear next to the PDF.

What works now:

- Digital (text) PDFs in the two synthetic layouts, including a password-protected one.
- Scanned PDFs are refused: no OCR engine is installed.
- Any other bank layout is refused.

Job records and copies of statements stay in the `.articlaw` folder in your home directory.
