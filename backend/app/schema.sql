-- Document Intelligence schema (PostgreSQL 16 + pgvector). Safe to run repeatedly.
CREATE EXTENSION IF NOT EXISTS vector;

-- One row per uploaded file.
CREATE TABLE IF NOT EXISTS documents (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    filename        text NOT NULL,
    kind            text,                                   -- pdf | image | spreadsheet | csv
    content_type    text,
    size_bytes      bigint NOT NULL,
    sha256          text NOT NULL,
    storage_path    text NOT NULL,                          -- file on disk, named by id (never by user input)
    status          text NOT NULL DEFAULT 'queued'
                    CHECK (status IN ('queued', 'processing', 'processed', 'failed')),
    stage           text,                                   -- reading | extracting | validating | indexing
    pages_total     int,
    pages_done      int NOT NULL DEFAULT 0,
    error           text,
    notes           jsonb NOT NULL DEFAULT '[]',
    timings         jsonb NOT NULL DEFAULT '{}',            -- milliseconds per stage
    uploaded_by     text,
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now(),
    processed_at    timestamptz
);
CREATE INDEX IF NOT EXISTS documents_status_idx ON documents (status, created_at DESC);
CREATE INDEX IF NOT EXISTS documents_sha_idx ON documents (sha256);

-- Text of every page (or sheet chunk), with a full-text index for keyword search.
CREATE TABLE IF NOT EXISTS pages (
    document_id     uuid NOT NULL REFERENCES documents (id) ON DELETE CASCADE,
    page_no         int NOT NULL,
    text            text NOT NULL DEFAULT '',
    method          text NOT NULL,                          -- text_layer | ocr | sheet | failed
    ocr_confidence  real,
    sheet_name      text,
    error           text,
    tsv             tsvector GENERATED ALWAYS AS (to_tsvector('simple', text)) STORED,
    PRIMARY KEY (document_id, page_no)
);
CREATE INDEX IF NOT EXISTS pages_tsv_idx ON pages USING gin (tsv);

-- One row per invoice found in a document. Typed columns for filtering; `data` holds the
-- full result: every field with confidence, evidence and source, plus line items.
CREATE TABLE IF NOT EXISTS invoices (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id         uuid NOT NULL REFERENCES documents (id) ON DELETE CASCADE,
    seq                 int NOT NULL,                       -- order within the document
    page_from           int,
    page_to             int,
    sheet_name          text,
    row_from            int,
    row_to              int,
    invoice_number      text,
    invoice_number_norm text,
    invoice_date        date,
    supplier_name       text,
    supplier_norm       text,
    customer_name       text,
    customer_norm       text,
    subtotal            numeric(18, 2),
    tax                 numeric(18, 2),
    total               numeric(18, 2),
    currency            text,
    data                jsonb NOT NULL,
    extractor           text NOT NULL,                      -- rules | llm+rules | table | manual
    ocr_confidence      real,
    review_status       text NOT NULL DEFAULT 'needs_review'
                        CHECK (review_status IN ('needs_review', 'auto_approved', 'approved', 'rejected')),
    error_count         int NOT NULL DEFAULT 0,
    warning_count       int NOT NULL DEFAULT 0,
    search_text         text NOT NULL DEFAULT '',
    tsv                 tsvector GENERATED ALWAYS AS (to_tsvector('simple', search_text)) STORED,
    created_at          timestamptz NOT NULL DEFAULT now(),
    updated_at          timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS invoices_doc_idx ON invoices (document_id, seq);
CREATE INDEX IF NOT EXISTS invoices_number_idx ON invoices (invoice_number_norm);
CREATE INDEX IF NOT EXISTS invoices_supplier_idx ON invoices (supplier_norm);
CREATE INDEX IF NOT EXISTS invoices_date_idx ON invoices (invoice_date);
CREATE INDEX IF NOT EXISTS invoices_total_idx ON invoices (total);
CREATE INDEX IF NOT EXISTS invoices_review_idx ON invoices (review_status);
CREATE INDEX IF NOT EXISTS invoices_tsv_idx ON invoices USING gin (tsv);

-- Problems found by validation and cross-checks. Rebuilt whenever an invoice changes.
CREATE TABLE IF NOT EXISTS validation_issues (
    id          bigserial PRIMARY KEY,
    invoice_id  uuid NOT NULL REFERENCES invoices (id) ON DELETE CASCADE,
    document_id uuid NOT NULL REFERENCES documents (id) ON DELETE CASCADE,
    code        text NOT NULL,
    severity    text NOT NULL CHECK (severity IN ('error', 'warning', 'info')),
    field       text,
    message     text NOT NULL,
    details     jsonb,
    created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS issues_invoice_idx ON validation_issues (invoice_id);
CREATE INDEX IF NOT EXISTS issues_code_idx ON validation_issues (code, severity);

-- Audit trail of manual corrections.
CREATE TABLE IF NOT EXISTS corrections (
    id          bigserial PRIMARY KEY,
    invoice_id  uuid NOT NULL REFERENCES invoices (id) ON DELETE CASCADE,
    field       text NOT NULL,
    old_value   jsonb,
    new_value   jsonb,
    reason      text,
    corrected_by text,
    created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS corrections_invoice_idx ON corrections (invoice_id, created_at);

-- Background job queue (claimed with SELECT ... FOR UPDATE SKIP LOCKED).
CREATE TABLE IF NOT EXISTS jobs (
    id           bigserial PRIMARY KEY,
    document_id  uuid NOT NULL REFERENCES documents (id) ON DELETE CASCADE,
    kind         text NOT NULL DEFAULT 'process',
    status       text NOT NULL DEFAULT 'queued'
                 CHECK (status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')),
    attempts     int NOT NULL DEFAULT 0,
    max_attempts int NOT NULL DEFAULT 3,
    run_after    timestamptz NOT NULL DEFAULT now(),
    locked_by    text,
    locked_at    timestamptz,
    last_error   text,
    created_at   timestamptz NOT NULL DEFAULT now(),
    updated_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS jobs_ready_idx ON jobs (run_after, id) WHERE status = 'queued';
CREATE INDEX IF NOT EXISTS jobs_document_idx ON jobs (document_id, id DESC);

-- Processing history: every stage of every attempt.
CREATE TABLE IF NOT EXISTS processing_events (
    id           bigserial PRIMARY KEY,
    document_id  uuid NOT NULL REFERENCES documents (id) ON DELETE CASCADE,
    job_id       bigint,
    stage        text NOT NULL,
    status       text NOT NULL,                        -- started | done | failed | info
    message      text,
    duration_ms  int,
    created_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS events_document_idx ON processing_events (document_id, id);

-- Text chunks with embeddings for semantic search.
CREATE TABLE IF NOT EXISTS chunks (
    id           bigserial PRIMARY KEY,
    document_id  uuid NOT NULL REFERENCES documents (id) ON DELETE CASCADE,
    invoice_id   uuid REFERENCES invoices (id) ON DELETE CASCADE,
    page_no      int,
    text         text NOT NULL,
    embedding    vector(384) NOT NULL
);
CREATE INDEX IF NOT EXISTS chunks_doc_idx ON chunks (document_id);
CREATE INDEX IF NOT EXISTS chunks_embedding_idx ON chunks USING hnsw (embedding vector_cosine_ops);
