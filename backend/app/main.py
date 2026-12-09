"""REST API: uploads, status, results, search, corrections and reprocessing.

Open http://localhost:8000/docs for the interactive API reference.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
import tempfile
import uuid
from contextlib import asynccontextmanager
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

from fastapi import Depends, FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from extraction.models import FIELDS
from pipeline.detect import UnsupportedFile, kind_for_name

from . import demo, jobs, repo, search
from .config import settings
from .db import connection, init_schema

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("api")
workers: jobs.Workers | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global workers
    settings.files_dir.mkdir(parents=True, exist_ok=True)
    init_schema()
    if settings.demo_mode:
        n = demo.load_samples()
        if n:
            log.info("demo mode: queued %d sample file(s)", n)
    if settings.workers > 0:
        workers = jobs.Workers(settings.workers)
        workers.start()
    if not settings.api_key:
        log.warning("API_KEY is not set: the API is open to anyone who can reach it. Set API_KEY outside local development.")
    yield
    if workers:
        workers.shutdown()


app = FastAPI(title="Document Intelligence API", version="1.0.0", lifespan=lifespan,
              description="Upload invoices, receipts, scans and spreadsheets; get validated, searchable invoice data.")
app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins, allow_methods=["GET", "POST", "PATCH", "DELETE"],
                   allow_headers=["Content-Type", "X-API-Key"])


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    if settings.frame_ancestors:     # e.g. Hugging Face shows a Space inside a frame on huggingface.co
        frame = f"frame-ancestors 'self' {settings.frame_ancestors}"
        csp = response.headers.get("Content-Security-Policy")
        response.headers["Content-Security-Policy"] = f"{csp}; {frame}" if csp else frame
    else:
        response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def require_key(request: Request) -> str:
    """With API_KEY set, every request needs the header X-API-Key."""
    if not settings.api_key:
        return "local"
    supplied = request.headers.get("x-api-key", "")
    if not hmac.compare_digest(supplied.encode(), settings.api_key.encode()):
        raise HTTPException(401, "Missing or wrong X-API-Key header.")
    return "api-key"


Auth = Depends(require_key)


def _uuid(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError:
        raise HTTPException(404, "Not found.") from None


def _safe_name(name: str | None) -> str:
    name = Path(name or "upload").name
    name = re.sub(r"[\x00-\x1f\x7f/\\]", "", name).strip() or "upload"
    return name[-200:]


# ---------------- health ----------------

@app.get("/api/health")
def health():
    with connection() as conn:
        q = conn.execute("""SELECT count(*) FILTER (WHERE status = 'queued') AS queued,
                                   count(*) FILTER (WHERE status = 'running') AS running FROM jobs""").fetchone()
    from extraction import llm
    import time as _t
    ai = "rules only" if settings.extractor == "rules" else (
        f"rules (Claude paused: {llm.breaker.reason})" if _t.time() < llm.breaker.until else
        f"Claude {settings.llm_model}" + (" + rules fallback" if settings.extractor == "auto" else ""))
    return {"ok": True, "database": True, "queue": q, "extractor": ai, "workers": settings.workers,
            "auth_required": bool(settings.api_key),
            "demo": {"retention_hours": settings.retention_hours, "max_file_mb": settings.max_file_mb,
                     "max_pages": settings.max_pages} if settings.demo_mode else None}


# ---------------- documents ----------------

@app.post("/api/documents", status_code=202, dependencies=[Auth])
async def upload(files: list[UploadFile] = File(..., description="PDF, JPG, PNG, TIFF, XLSX, XLS or CSV files")):
    if not files:
        raise HTTPException(400, "No files were sent.")
    if len(files) > settings.max_files_per_upload:
        raise HTTPException(400, f"At most {settings.max_files_per_upload} files per upload.")
    if settings.max_documents:
        with connection() as conn:
            stored = conn.execute("SELECT count(*) AS n FROM documents").fetchone()["n"]
        if stored + len(files) > settings.max_documents:
            raise HTTPException(429, f"This server keeps at most {settings.max_documents} documents. "
                                     "Delete some, or try again after older uploads expire.")
    limit = settings.max_file_mb * 1024 * 1024
    accepted, rejected = [], []
    for f in files:
        name = _safe_name(f.filename)
        try:
            kind = kind_for_name(name)
        except UnsupportedFile as e:
            rejected.append({"filename": name, "error": str(e)})
            continue
        file_id = uuid.uuid4()
        dest = settings.files_dir / f"{file_id}{Path(name).suffix.lower()}"
        sha, size = hashlib.sha256(), 0
        fd, tmp = tempfile.mkstemp(dir=settings.files_dir, prefix=".upload-")
        try:
            with os.fdopen(fd, "wb") as out:
                while chunk := await f.read(1024 * 1024):
                    size += len(chunk)
                    if size > limit:
                        raise ValueError(f"larger than the {settings.max_file_mb} MB limit")
                    sha.update(chunk)
                    out.write(chunk)
            if size == 0:
                raise ValueError("the file is empty")
            os.replace(tmp, dest)
        except ValueError as e:
            os.unlink(tmp)
            rejected.append({"filename": name, "error": f"Not accepted: {e}."})
            continue
        with connection() as conn:
            doc = repo.create_document(conn, filename=name, kind=kind, content_type=f.content_type, size=size,
                                       sha256=sha.hexdigest(), storage_path=str(dest), uploaded_by=None)
            same = conn.execute("SELECT id, filename FROM documents WHERE sha256 = %s AND id <> %s ORDER BY created_at LIMIT 1",
                                (doc["sha256"], doc["id"])).fetchone()
            if same:
                repo.event(conn, doc["id"], "upload", "info",
                           f"identical to {same['filename']} uploaded earlier; its invoices will be flagged as duplicates")
            job_id = jobs.enqueue(conn, doc["id"])
        accepted.append({"id": str(doc["id"]), "filename": name, "kind": kind, "size_bytes": size,
                         "status": "queued", "job_id": job_id})
    if workers:
        workers.notify()
    if not accepted:
        return JSONResponse({"accepted": [], "rejected": rejected}, status_code=400)
    return {"accepted": accepted, "rejected": rejected}


DOC_COLS = """d.id, d.filename, d.kind, d.size_bytes, d.status, d.stage, d.pages_total, d.pages_done, d.error,
              d.notes, d.timings, d.created_at, d.updated_at, d.processed_at,
              (SELECT count(*) FROM invoices i WHERE i.document_id = d.id) AS invoice_count,
              (SELECT count(*) FROM invoices i WHERE i.document_id = d.id AND i.review_status = 'needs_review') AS review_count,
              (SELECT count(*) FROM validation_issues v WHERE v.document_id = d.id AND v.severity = 'error') AS error_count"""


@app.get("/api/documents", dependencies=[Auth])
def list_documents(status: Literal["queued", "processing", "processed", "failed"] | None = None,
                   q: str | None = Query(None, max_length=200), limit: int = Query(50, ge=1, le=500),
                   offset: int = Query(0, ge=0)):
    where, params = ["TRUE"], []
    if status:
        where.append("d.status = %s"); params.append(status)
    if q:
        where.append("d.filename ILIKE %s"); params.append(f"%{q}%")
    w = " AND ".join(where)
    with connection() as conn:
        total = conn.execute(f"SELECT count(*) AS n FROM documents d WHERE {w}", params).fetchone()["n"]
        rows = conn.execute(f"SELECT {DOC_COLS} FROM documents d WHERE {w} ORDER BY d.created_at DESC LIMIT %s OFFSET %s",
                            params + [limit, offset]).fetchall()
    return {"total": total, "items": rows}


@app.get("/api/documents/{doc_id}", dependencies=[Auth])
def get_document(doc_id: str):
    doc_id = _uuid(doc_id)
    with connection() as conn:
        doc = conn.execute(f"SELECT {DOC_COLS} FROM documents d WHERE d.id = %s", (doc_id,)).fetchone()
        if not doc:
            raise HTTPException(404, "Document not found.")
        doc["pages"] = conn.execute("""SELECT page_no, method, ocr_confidence, sheet_name, error, length(text) AS chars
                                       FROM pages WHERE document_id = %s ORDER BY page_no LIMIT 2000""", (doc_id,)).fetchall()
        doc["invoices"] = search.filter_invoices(conn, document_id=doc_id, sort="newest", limit=1000)["items"]
        doc["invoices"].sort(key=lambda r: r["seq"])
        doc["events"] = conn.execute("""SELECT stage, status, message, duration_ms, job_id, created_at FROM processing_events
                                        WHERE document_id = %s ORDER BY id""", (doc_id,)).fetchall()
        doc["jobs"] = conn.execute("""SELECT id, status, attempts, max_attempts, last_error, created_at, updated_at
                                      FROM jobs WHERE document_id = %s ORDER BY id DESC""", (doc_id,)).fetchall()
    return doc


@app.get("/api/documents/{doc_id}/status", dependencies=[Auth])
def document_status(doc_id: str):
    with connection() as conn:
        row = conn.execute("""SELECT id, status, stage, pages_done, pages_total, error, updated_at
                              FROM documents WHERE id = %s""", (_uuid(doc_id),)).fetchone()
    if not row:
        raise HTTPException(404, "Document not found.")
    return row


@app.get("/api/documents/{doc_id}/pages/{page_no}", dependencies=[Auth])
def get_page(doc_id: str, page_no: int):
    with connection() as conn:
        row = conn.execute("""SELECT page_no, text, method, ocr_confidence, sheet_name, error FROM pages
                              WHERE document_id = %s AND page_no = %s""", (_uuid(doc_id), page_no)).fetchone()
    if not row:
        raise HTTPException(404, "Page not found.")
    return row


@app.get("/api/documents/{doc_id}/file", dependencies=[Auth])
def get_file(doc_id: str):
    with connection() as conn:
        row = conn.execute("SELECT filename, storage_path FROM documents WHERE id = %s", (_uuid(doc_id),)).fetchone()
    if not row or not Path(row["storage_path"]).is_file():
        raise HTTPException(404, "File not found.")
    return FileResponse(row["storage_path"], filename=row["filename"],
                        headers={"Content-Security-Policy": "sandbox"})


@app.post("/api/documents/{doc_id}/reprocess", status_code=202, dependencies=[Auth])
def reprocess(doc_id: str):
    doc_id = _uuid(doc_id)
    with connection() as conn:
        doc = conn.execute("SELECT status FROM documents WHERE id = %s FOR UPDATE", (doc_id,)).fetchone()
        if not doc:
            raise HTTPException(404, "Document not found.")
        if doc["status"] == "processing":
            raise HTTPException(409, "The document is being processed right now.")
        job_id = jobs.enqueue(conn, doc_id, "reprocess")
    if workers:
        workers.notify()
    return {"id": doc_id, "status": "queued", "job_id": job_id}


@app.post("/api/jobs/reprocess-failed", status_code=202, dependencies=[Auth])
def reprocess_failed():
    with connection() as conn:
        ids = [r["id"] for r in conn.execute("SELECT id FROM documents WHERE status = 'failed'").fetchall()]
        for d in ids:
            jobs.enqueue(conn, d, "reprocess")
    if workers:
        workers.notify()
    return {"requeued": len(ids), "ids": [str(i) for i in ids]}


@app.delete("/api/documents/{doc_id}", dependencies=[Auth])
def delete_document(doc_id: str):
    doc_id = _uuid(doc_id)
    with connection() as conn:
        row = conn.execute("SELECT status, uploaded_by FROM documents WHERE id = %s", (doc_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Document not found.")
        if row["status"] == "processing":
            raise HTTPException(409, "The document is being processed right now.")
        if settings.demo_mode and row["uploaded_by"] == demo.SAMPLE:
            raise HTTPException(403, "Sample files can't be deleted on the demo. Reprocess one to undo your changes.")
        path = repo.delete_document(conn, doc_id)
    Path(path).unlink(missing_ok=True)
    return {"deleted": doc_id}


# ---------------- invoices ----------------

@app.get("/api/invoices", dependencies=[Auth])
def list_invoices(q: str | None = Query(None, max_length=200), supplier: str | None = Query(None, max_length=200),
                  customer: str | None = Query(None, max_length=200), currency: str | None = Query(None, max_length=3),
                  date_from: date | None = None, date_to: date | None = None,
                  min_total: Decimal | None = None, max_total: Decimal | None = None,
                  review_status: Literal["needs_review", "auto_approved", "approved", "rejected"] | None = None,
                  issue: str | None = Query(None, max_length=40), document_id: str | None = None,
                  sort: Literal["newest", "date", "total", "supplier", "issues"] = "newest",
                  limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0)):
    with connection() as conn:
        return search.filter_invoices(conn, q=q, supplier=supplier, customer=customer, currency=currency,
                                      date_from=date_from, date_to=date_to, min_total=min_total, max_total=max_total,
                                      review_status=review_status, issue=issue,
                                      document_id=_uuid(document_id) if document_id else None,
                                      sort=sort, limit=limit, offset=offset)


@app.get("/api/invoices/{invoice_id}", dependencies=[Auth])
def get_invoice(invoice_id: str):
    with connection() as conn:
        d = repo.invoice_detail(conn, _uuid(invoice_id))
    if not d:
        raise HTTPException(404, "Invoice not found.")
    return d


class LineItemIn(BaseModel):
    description: str | None = Field(None, max_length=300)
    quantity: str | float | None = None
    unit_price: str | float | None = None
    amount: str | float | None = None


class CorrectionIn(BaseModel):
    fields: dict[str, Any] = Field(default_factory=dict, description=f"Any of: {', '.join(FIELDS)}. Use null to clear.")
    line_items: list[LineItemIn] | None = Field(None, max_length=500, description="Replaces all line items when given.")
    reason: str | None = Field(None, max_length=500)
    corrected_by: str | None = Field(None, max_length=100)


@app.patch("/api/invoices/{invoice_id}", dependencies=[Auth])
def correct_invoice(invoice_id: str, body: CorrectionIn):
    if not body.fields and body.line_items is None:
        raise HTTPException(400, "Nothing to change.")
    try:
        with connection() as conn:
            return repo.apply_correction(conn, _uuid(invoice_id), body.fields,
                                         [li.model_dump() for li in body.line_items] if body.line_items is not None else None,
                                         body.reason, body.corrected_by)
    except LookupError:
        raise HTTPException(404, "Invoice not found.") from None
    except repo.CorrectionError as e:
        raise HTTPException(422, str(e)) from None


class ReviewIn(BaseModel):
    status: Literal["approved", "rejected", "needs_review"]
    reason: str | None = Field(None, max_length=500)
    reviewed_by: str | None = Field(None, max_length=100)


@app.post("/api/invoices/{invoice_id}/review", dependencies=[Auth])
def review_invoice(invoice_id: str, body: ReviewIn):
    with connection() as conn:
        d = repo.set_review(conn, _uuid(invoice_id), body.status, body.reviewed_by, body.reason)
    if not d:
        raise HTTPException(404, "Invoice not found.")
    return d


# ---------------- search and stats ----------------

@app.get("/api/search", dependencies=[Auth])
def search_documents(q: str = Query(..., min_length=1, max_length=300),
                     mode: Literal["keyword", "semantic", "hybrid"] = "hybrid", limit: int = Query(20, ge=1, le=100)):
    with connection() as conn:
        if mode == "keyword":
            items = search.keyword_search(conn, q, limit)
        elif mode == "semantic":
            items = search.semantic_search(conn, q, limit)
        else:
            items = search.hybrid_search(conn, q, limit)
    return {"query": q, "mode": mode, "items": items}


@app.get("/api/stats", dependencies=[Auth])
def stats():
    with connection() as conn:
        docs = conn.execute("SELECT status, count(*) AS n FROM documents GROUP BY status").fetchall()
        inv = conn.execute("SELECT review_status, count(*) AS n FROM invoices GROUP BY review_status").fetchall()
        issues = conn.execute("""SELECT code, severity, count(*) AS n FROM validation_issues
                                 GROUP BY code, severity ORDER BY n DESC""").fetchall()
        speed = conn.execute("""SELECT count(*) AS n, avg((timings->>'total_ms')::int) AS avg_ms,
                                       sum(pages_total) AS pages FROM documents WHERE status = 'processed'""").fetchone()
    return {"documents": {r["status"]: r["n"] for r in docs}, "invoices": {r["review_status"]: r["n"] for r in inv},
            "issues": issues, "processing": speed}


# ---------------- the web app ----------------

_dist = Path(__file__).resolve().parents[2] / "frontend" / "dist"
if _dist.is_dir():
    app.mount("/", StaticFiles(directory=_dist, html=True), name="web")
