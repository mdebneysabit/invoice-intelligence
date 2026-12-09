# Walkthrough video: script (about 7 minutes)

Before recording: `./start.sh`, open http://localhost:8000, start with an empty database
(`rm -rf ~/.cache/invoice-intelligence/pg ~/.cache/invoice-intelligence/files` while the server is stopped),
and have `eval/data_heldout/` ready in Finder.

## 1. The problem (30 s)

"Finance teams receive invoices as PDFs, scans, phone photos and spreadsheets. This system reads all of
them, extracts the invoice fields as JSON, checks the numbers, cross-checks documents against
spreadsheets, and sends only the doubtful ones to a person."

Show the README table that maps each requirement to code.

## 2. Upload a mixed batch (1 min)

Drag in: two digital PDFs, a scanned PDF, the duplicate `_copy_scan.pdf`, two photos (one TIFF), the
25-invoice PDF, `register_q3.xlsx`, `payables_export.csv` and two files from `broken/`.

Point out: progress bars per file, OCR pages counted, the broken files failing with a plain reason
("The PDF is damaged…", "named .xlsx but its content is not…"), and "Retry failed".

## 3. One invoice in detail (1.5 min)

Open a scanned invoice. Show:

- each field with its confidence bar, its source, and the exact text it was read from;
- the checks at the top: e.g. *Total does not add up* on a seeded error, *also appears in register_q3.xlsx
  with different values* with the link to the other invoice;
- line items.

Correct a value (e.g. the total), give a reason, save: the checks rerun, the error disappears, the change
history shows before/after/who/why. Approve the invoice.

## 4. Documents and history (45 s)

Open the 25-invoice PDF: invoices found per page range, the pages strip (text layer vs OCR, with
confidence), and the processing history with time per stage. Open one page's text.

## 5. Find things (1 min)

Invoices tab: filter *Needs review*, then issue *Duplicate*, then a date range and minimum total.

Search tab: `laptop servicing` in *Meaning* mode finds "Laptop repair" with no shared word; `toner` in
*Exact words* highlights the match; *Best of both* merges them.

## 6. Under the hood (1.5 min)

Show `docs/ARCHITECTURE.md` diagrams: API, PostgreSQL job queue with `SKIP LOCKED`, workers, pgvector.
Mention: retries with back-off, crash recovery, damaged files not retried, per-invoice-number locks for
duplicate checks.

Show `extraction/llm.py`: structured output, and grounding: a value Claude returns is dropped unless its
quote is in the document. Be clear that Claude extraction is built and tested with a fake client but has not
been measured on real calls (no credits); the numbers shown are rules-only.

Open http://localhost:8000/docs for the API.

## 7. Evidence it works (1 min)

Run the tests (`pytest`: 79 tests in about 5 s). Show `docs/EVALUATION.md`: held-out seed, 99.6% field
accuracy, 406/406 line items, 100% of problem invoices flagged, every misread caught by a check, speed per
page. Then the honest limits: synthetic data, five layouts, simulated photos, Claude not yet measured.

## 8. Close (15 s)

"Next: label 50–100 real invoices, enable Claude for layouts the rules don't know, and measure both on the
same pipeline."
