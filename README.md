# Document Intelligence: invoices from PDFs, scans, photos and spreadsheets

Upload invoices, receipts, scanned or photographed pages, and Excel/CSV registers. The system reads them
(with OCR where needed), extracts the invoice fields and line items as structured JSON, checks them,
cross-checks documents against spreadsheets, flags anything that needs a person, and makes everything
searchable by keyword and by meaning. Reviewers correct values in a web UI; every change is recorded.

**Live demo: https://invoice-intelligence-i2av.onrender.com** — sample files are preloaded; please don't upload
confidential documents. It runs on Render's free plan (512 MB, a tenth of a CPU, [`render.yaml`](render.yaml)):
after 15 idle minutes it sleeps, so the first visit can take about a minute; uploads are deleted after
24 hours; extraction there is rules-only (no AI calls); OCR of a scanned page takes about 30 s.

| Requirement | Where it is |
|---|---|
| PDF (text and scanned, 1000+ pages), JPG, PNG, TIFF, XLSX, XLS, CSV | [`backend/pipeline`](backend/pipeline) |
| OCR for scans and poor photos (deskew, background flattening, denoise) | [`pipeline/ocr.py`](backend/pipeline/ocr.py) |
| Several invoices in one PDF; several sheets in one workbook | [`pipeline/process.py`](backend/pipeline/process.py), [`pipeline/sheets.py`](backend/pipeline/sheets.py) |
| Damaged, empty and renamed files fail cleanly with a clear message | [`pipeline/detect.py`](backend/pipeline/detect.py) |
| Fields + line items as JSON, never invented | [`extraction/`](backend/extraction): rules with evidence, optional Claude with grounding |
| Validation: missing fields, bad numbers, arithmetic, dates, duplicates | [`validation/rules.py`](backend/validation/rules.py) |
| PDF ↔ PDF and PDF ↔ Excel cross-verification | [`validation/crosscheck.py`](backend/validation/crosscheck.py) |
| REST API: upload, status, results, search, corrections, reprocess | [`app/main.py`](backend/app/main.py), live docs at `/docs` |
| Background jobs with retries and crash recovery | [`app/jobs.py`](backend/app/jobs.py) (PostgreSQL queue, `SKIP LOCKED`) |
| Database: metadata, text, results, issues, corrections, history | [`app/schema.sql`](backend/app/schema.sql) |
| Keyword, semantic and hybrid search | [`app/search.py`](backend/app/search.py) (PostgreSQL full text + pgvector) |
| Web UI: upload, progress, results, issues, corrections, search | [`frontend/`](frontend) (React + TypeScript) |
| Tests | [`backend/tests`](backend/tests): 79 tests, about 5 seconds |
| Evaluation on labelled data | [`eval/`](eval), report in [`docs/EVALUATION.md`](docs/EVALUATION.md) |
| Architecture and schema | [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) |
| AI use disclosure and prompts | [`docs/AI_DISCLOSURE.md`](docs/AI_DISCLOSURE.md) |

## Results in brief

Measured end to end through the API on a **held-out** labelled set (63 files, 888 invoices, a generator seed
the rules were never tuned on). Full report, method and caveats: [`docs/EVALUATION.md`](docs/EVALUATION.md).

| | Result |
|---|---|
| Field accuracy, 122 invoices across digital PDFs, scans, photos, spreadsheets | **99.6%** (8 fields each) |
| Line items found | 406 / 406 |
| 1000-page PDF with 766 invoices | 100% of fields, results ready in 1.7 s |
| Valid files processed / broken files rejected with a message | 100% / 100% |
| Invoices that should be reviewed and were flagged | 100% |
| Median time per scanned page / simulated photo | 1.2 s / 1.0 s |

These numbers come from **rule-based extraction**. The Claude extraction path is built and unit-tested with a
fake client, but has **not** been evaluated on real API calls yet (the account had no credits), so no accuracy
is claimed for it. The test set is synthetic; see the limitations in the evaluation report.

## Run it

Needs Python 3.12, Node 20+ and Tesseract 5 (`brew install tesseract` or `apt install tesseract-ocr`).

```bash
./start.sh
```

Then open http://localhost:8000 (the web app) or http://localhost:8000/docs (the API). The first start
creates a virtual environment, installs packages, builds the web app and starts an embedded PostgreSQL 16
with pgvector under `~/.cache/invoice-intelligence`. Nothing else to install or configure.

For development, run the API and the Vite dev server separately:

```bash
cd backend && ../.venv/bin/uvicorn app.main:app --reload --port 8000
```

```bash
cd frontend && npm run dev
```

### Using Claude for extraction (optional)

With working Claude API credentials the system extracts with Claude and the rules together, and keeps a
value only when its quoted evidence is really in the document. Sign in once on this machine:

```bash
ant auth login   # or set ANTHROPIC_API_KEY
```

If Claude Code warns that its own `/login` is expiring, run `/login` there first; otherwise Claude Code can
switch to this sign-in and bill that Console organization.

`EXTRACTOR=auto` (the default) uses Claude when it works and falls back to rules on any failure (no
credentials, no credits, outage); `EXTRACTOR=rules` never calls it; `EXTRACTOR=llm` fails the job instead of
falling back.

### Configuration

All optional, as environment variables.

| Variable | Default | Meaning |
|---|---|---|
| `DATABASE_URL` | embedded PostgreSQL | Use your own PostgreSQL 16 with the `vector` extension |
| `DATA_DIR` | `~/.cache/invoice-intelligence` | Uploaded files, embedded database, models (no spaces in the path) |
| `API_KEY` | none | When set, every API call needs the header `X-API-Key` |
| `CORS_ORIGINS` | `http://localhost:5173` | Browser origins allowed to call the API |
| `WORKERS` | 2 | Background jobs at once in the API process; `python -m app.worker` adds more processes |
| `OCR_THREADS` | CPUs − 2 | Pages OCR'd in parallel within one document |
| `MAX_FILE_MB` / `MAX_PAGES` / `MAX_SHEET_ROWS` | 100 / 2000 / 200000 | Input limits |
| `EXTRACTOR` | `auto` | `auto`, `rules` or `llm` |
| `LLM_MODEL` / `LLM_EFFORT` | `claude-opus-5-5` / `medium` | Claude model and effort |
| `EMBEDDER` | `fastembed` | Local `BAAI/bge-small-en-v1.5`; `hash` for tests |

Set `API_KEY` before exposing the server beyond your own machine.

## API

Interactive reference at `/docs`. The main calls:

| Method | Path | What it does |
|---|---|---|
| `POST` | `/api/documents` | Upload one or more files (multipart field `files`); returns 202 and queues a job per file |
| `GET` | `/api/documents` | List documents with status, invoice and review counts |
| `GET` | `/api/documents/{id}` | One document: pages, invoices found, processing history, jobs |
| `GET` | `/api/documents/{id}/status` | Status, stage and page progress, for polling |
| `GET` | `/api/documents/{id}/pages/{n}` | Text of one page, how it was read, OCR confidence |
| `GET` | `/api/documents/{id}/file` | The original file |
| `POST` | `/api/documents/{id}/reprocess` | Read the file again |
| `POST` | `/api/jobs/reprocess-failed` | Requeue every failed document |
| `DELETE` | `/api/documents/{id}` | Delete a document and its data |
| `GET` | `/api/invoices` | Filter: `q`, `supplier`, `customer`, `currency`, `date_from`, `date_to`, `min_total`, `max_total`, `review_status`, `issue`, `sort` |
| `GET` | `/api/invoices/{id}` | Fields with confidence, evidence and source; line items; issues; correction history |
| `PATCH` | `/api/invoices/{id}` | Correct fields and/or line items; checks run again |
| `POST` | `/api/invoices/{id}/review` | Approve, reject, or send back to review |
| `GET` | `/api/search?q=&mode=` | `keyword`, `semantic` or `hybrid` search |
| `GET` | `/api/stats` | Counts by status, issue type, and processing time |

Example:

```bash
curl -F files=@invoice.pdf -F files=@register.xlsx http://localhost:8000/api/documents
curl http://localhost:8000/api/documents/<id>/status
curl "http://localhost:8000/api/invoices?review_status=needs_review"
curl "http://localhost:8000/api/search?q=laptop%20servicing&mode=hybrid"
```

## How it works

1. **Upload.** Files are streamed to disk under a random name, size-limited, hashed, and checked by their
   bytes (a PNG renamed `.pdf` or a truncated file is refused with a clear reason). A job is queued.
2. **Read.** PDFs use the text layer when there is one; pages without text are rendered at 300 dpi and OCR'd
   in parallel. Images are cleaned before OCR: deskew, background flattening for uneven light, contrast,
   and a denoise or rotation pass only when confidence is low. Spreadsheets are read per sheet; header rows
   are found by fuzzy matching ("Bill No", "Gross", "VAT"…), and line-item sheets are joined to their
   invoices.
3. **Split.** A PDF holding many invoices is split where a new invoice number starts.
4. **Extract.** Rules read each field with the line it came from (the evidence) and a confidence. With
   Claude enabled, its JSON answer (structured output) is kept only where the quoted evidence is in the
   text and the value is in the quote; where Claude and the rules agree confidence rises, where they
   disagree it drops and the field is flagged.
5. **Validate.** Missing fields, amounts that don't add up (subtotal + tax = total; line items = subtotal;
   quantity × price = amount), negative or zero totals, odd tax rates, future, very old or ambiguous dates,
   low confidence. Then cross-checks against everything stored: the same invoice in two documents is a
   duplicate; in a document and a spreadsheet with the same values it is cross-verified, with different
   values a mismatch. Anything with an error or warning goes to review.
6. **Index.** Page text gets a full-text index; page windows, invoice summaries and line items get local
   embeddings in pgvector for search by meaning.
7. **Review.** The UI shows each value next to the text it was read from. Corrections are validated, saved
   with who, when and why, and the checks rerun, including on the other invoices a cross-check involved.

## Tests and evaluation

```bash
cd backend && ../.venv/bin/python -m pytest tests -q
```

79 tests cover number and date parsing, rule extraction, Claude extraction (with a fake client: grounding,
invented values, disagreement, no credits, refusals), every validation rule, every input type including OCR
and damaged files, and the API end to end (upload, jobs, retries with back-off, crash recovery,
duplicates, cross-checks, corrections, review, search, filters, API key, size limit).

```bash
.venv/bin/python eval/generate.py --seed 2027 --out eval/data_heldout
eval/run_eval.sh
```

builds the labelled set and evaluates it through a fresh API. See [`docs/EVALUATION.md`](docs/EVALUATION.md).

## Project layout

```
backend/
  app/          API, database, job queue, search, embeddings
  pipeline/     file checks, PDF/image/spreadsheet readers, OCR, splitting
  extraction/   rules, Claude extraction and grounding, normalisation
  validation/   field and arithmetic checks, cross-document checks
  tests/
frontend/       React + TypeScript web app
eval/           labelled data generator, metrics, end-to-end runner, results
docs/           architecture, evaluation, AI disclosure, walkthrough
```

## Known limitations

- Rule-based extraction is tuned to common invoice layouts. Unusual layouts lose accuracy; that is the case
  Claude extraction is for, and it has not been measured yet.
- OCR can confuse O and 0 inside invoice numbers. Such numbers are flagged for review rather than guessed.
- Reprocessing a document replaces its extracted invoices, including manual corrections (the UI warns).
- Handwriting is not supported.
- The evaluation data is synthetic. Real supplier documents will be messier; see the report.
