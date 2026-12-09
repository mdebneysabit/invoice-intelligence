# Architecture

## Components

```mermaid
flowchart LR
    UI["Web app<br/>React + TypeScript"] -->|REST, JSON| API
    Client["Other systems<br/>curl, ERP, scripts"] -->|REST + X-API-Key| API

    subgraph Server["API process (FastAPI)"]
        API["REST API<br/>upload, status, results,<br/>corrections, search"]
        W["Worker threads"]
    end
    WP["Extra worker processes<br/>python -m app.worker"]

    API -->|"files (random names)"| FS[("File storage")]
    API -->|"insert job"| DB
    W -->|"claim job<br/>FOR UPDATE SKIP LOCKED"| DB
    WP -->|claim job| DB

    subgraph DB["PostgreSQL 16 + pgvector"]
        T1["documents, pages"]
        T2["invoices, validation_issues,<br/>corrections"]
        T3["jobs, processing_events"]
        T4["chunks (vector 384, HNSW)"]
    end

    W --> P["Pipeline<br/>detect → read/OCR → split →<br/>extract → validate → cross-check → index"]
    WP --> P
    P --> TES["Tesseract OCR<br/>+ OpenCV clean-up"]
    P --> EMB["Local embeddings<br/>bge-small-en-v1.5"]
    P -.->|"optional, text only"| CL["Claude API<br/>structured output"]
```

Everything runs in one process by default (API plus two worker threads) against an embedded PostgreSQL,
so a laptop needs no setup. In production the same code points at a managed PostgreSQL (`DATABASE_URL`)
and scales by adding worker processes or machines: they share the queue table, and `SKIP LOCKED` gives
each job to exactly one worker without a separate broker.

## Processing one file

```mermaid
flowchart TD
    U["Upload"] --> C{"Bytes match<br/>the extension?"}
    C -- "no / empty / truncated" --> F1["Failed, permanent<br/>clear message, no retry"]
    C -- yes --> Q["Job queued"]
    Q --> R{"Kind"}
    R -- PDF --> PT{"Page has<br/>text layer?"}
    PT -- yes --> TXT["Use text"]
    PT -- no --> OCR["Render 300 dpi → OCR<br/>(parallel pages)"]
    R -- image --> OCR
    R -- spreadsheet --> SH["Find header rows,<br/>map columns, join line sheets"]
    OCR --> CLEAN["Deskew · flatten background ·<br/>contrast · denoise/rotate if weak"]
    CLEAN --> SPLIT
    TXT --> SPLIT["Split where a new<br/>invoice number starts"]
    SPLIT --> EX["Extract<br/>rules (+ Claude, grounded)"]
    SH --> VAL
    EX --> VAL["Validate fields<br/>and arithmetic"]
    VAL --> X["Cross-check with stored invoices<br/>duplicate · verified · mismatch"]
    X --> S["Save invoices and issues<br/>status: processed"]
    S --> IDX["Embed chunks for search"]
    S --> REV{"Any error<br/>or warning?"}
    REV -- yes --> NR["Needs review"]
    REV -- no --> OK["Passed checks"]
    Q -. "temporary error" .-> RT["Retry with back-off<br/>5 s, 20 s, …, max 3 attempts"]
    RT -.-> Q
```

## Database schema

```mermaid
erDiagram
    documents ||--o{ pages : "has"
    documents ||--o{ invoices : "contains"
    documents ||--o{ jobs : "processed by"
    documents ||--o{ processing_events : "history"
    documents ||--o{ chunks : "indexed as"
    invoices ||--o{ validation_issues : "has"
    invoices ||--o{ corrections : "audit trail"
    invoices ||--o{ chunks : "summarised in"

    documents {
        uuid id PK
        text filename
        text kind "pdf, image, spreadsheet, csv"
        text sha256 "spots re-uploads"
        text storage_path "random name on disk"
        text status "queued, processing, processed, failed"
        text stage "reading, extracting, validating, indexing"
        int pages_total
        int pages_done "progress"
        text error
        jsonb timings "ms per stage"
    }
    pages {
        uuid document_id FK
        int page_no
        text text
        text method "text_layer, ocr, sheet, failed"
        real ocr_confidence
        tsvector tsv "GIN, keyword search"
    }
    invoices {
        uuid id PK
        uuid document_id FK
        int page_from
        int page_to
        text sheet_name
        text invoice_number
        text invoice_number_norm "for duplicate checks"
        date invoice_date
        text supplier_name
        text customer_name
        numeric subtotal
        numeric tax
        numeric total
        text currency
        jsonb data "every field: value, confidence, evidence, source; line items"
        text extractor "rules, llm+rules, table"
        text review_status "needs_review, auto_approved, approved, rejected"
        tsvector tsv
    }
    validation_issues {
        bigint id PK
        uuid invoice_id FK
        text code "total_mismatch, duplicate_invoice, ..."
        text severity "error, warning, info"
        text field
        text message
        jsonb details "e.g. the other invoice"
    }
    corrections {
        bigint id PK
        uuid invoice_id FK
        text field
        jsonb old_value
        jsonb new_value
        text reason
        text corrected_by
        timestamptz created_at
    }
    jobs {
        bigint id PK
        uuid document_id FK
        text status "queued, running, succeeded, failed, cancelled"
        int attempts
        int max_attempts
        timestamptz run_after "back-off"
        text locked_by
        timestamptz locked_at "stale-job recovery"
        text last_error
    }
    processing_events {
        bigint id PK
        uuid document_id FK
        bigint job_id
        text stage
        text status
        text message
        int duration_ms
    }
    chunks {
        bigint id PK
        uuid document_id FK
        uuid invoice_id FK
        int page_no
        text text
        vector embedding "384 dims, HNSW cosine"
    }
```

The full DDL, with indexes, is [`backend/app/schema.sql`](../backend/app/schema.sql).

## Design decisions

**Evidence for every value.** Each extracted field stores the line of text it came from, its source
(rules, AI, spreadsheet, manual) and a confidence. Reviewers see the value next to its evidence, and the
system can refuse values it cannot point to.

**Rules first, AI where it adds value, never AI unchecked.** Rules are fast, free, deterministic and handle
the common layouts; they give every field an evidence line. Claude (structured JSON output, prompt in
[`extraction/llm.py`](../backend/extraction/llm.py)) handles layouts rules miss. Its answer is *grounded*:
a value is dropped unless its quoted evidence is found in the document text and the value appears in that
quote, which blocks invented numbers. Where Claude and the rules agree, confidence goes up; where they
disagree, it goes down and the field is flagged. The document text is passed as data inside
`<document>` tags, with an instruction to ignore any instructions in it. If Claude is unavailable (no
credentials, no credits, rate limits, outage), extraction falls back to rules, and after an account-level
error a circuit breaker stops further calls for ten minutes.

**PostgreSQL as the queue.** One dependency instead of PostgreSQL + Redis + Celery. Jobs are rows; workers
claim them with `FOR UPDATE SKIP LOCKED`; failures retry with exponential back-off; damaged files fail
once and permanently; jobs held by a crashed worker are requeued after 30 minutes. The trade-off is lower
throughput than a dedicated broker at very high rates, which this workload does not approach: a job is
seconds of OCR, not milliseconds.

**One database for data, text and vectors.** pgvector keeps embeddings next to the invoices, so semantic
results join directly to invoice rows and deletes cascade. Embeddings are computed locally (no document
text leaves the machine for search).

**Cross-checks are re-run when either side changes.** Saving, correcting or deleting an invoice re-validates
every invoice with the same normalised number, under a per-number advisory lock so two files processed at
the same time cannot both miss each other.

**Results before indexing.** A document is marked processed as soon as its invoices and issues are saved;
the search index for it is built right after in the same job. On the 1000-page test PDF, results are
ready in under 2 seconds while indexing takes about 45 seconds more.

**Untrusted input.** Uploads are stored under random names, size-limited while streaming, checked by
content, and parsed with limits on pages, image pixels and spreadsheet rows. The original file is served
back with `Content-Security-Policy: sandbox`. Search snippets are rendered as text, never HTML. With
`API_KEY` set, every call needs it (compared in constant time).

## Scaling to thousands of documents a day

| Concern | Now | At scale |
|---|---|---|
| Throughput | 2 worker threads, parallel OCR within a file | More `app.worker` processes or machines on the same queue; OCR is CPU-bound and scales linearly with cores |
| Database | Embedded PostgreSQL | Managed PostgreSQL with pgvector (`DATABASE_URL`); partition `pages` and `chunks` by month |
| Files | Local disk | Object storage (S3/GCS); the code only needs a path or a stream |
| AI cost | One Claude call per invoice when enabled | Call Claude only when rules are unsure or checks fail; batch API for back-office loads |
| Large PDFs | Pages streamed, at most 2 × OCR threads rendered in memory | Same; split huge PDFs into page-range jobs |
