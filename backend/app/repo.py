"""Reading and writing documents, invoices, issues, corrections and history."""
from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from extraction.models import AMOUNT_FIELDS, FIELDS, Extraction, FieldValue, LineItem
from extraction.normalize import normalize_invoice_number, normalize_name, parse_amount, parse_date
from pipeline.process import Result
from validation import crosscheck
from validation.rules import needs_review, validate

from . import embeddings


# ---------- documents and history ----------

def create_document(conn, *, filename: str, kind: str, content_type: str | None, size: int, sha256: str,
                    storage_path: str, uploaded_by: str | None) -> dict:
    return conn.execute(
        """INSERT INTO documents (filename, kind, content_type, size_bytes, sha256, storage_path, uploaded_by)
           VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING *""",
        (filename, kind, content_type, size, sha256, storage_path, uploaded_by)).fetchone()


def event(conn, document_id, stage: str, status: str, message: str | None = None,
          duration_ms: int | None = None, job_id: int | None = None) -> None:
    conn.execute("""INSERT INTO processing_events (document_id, job_id, stage, status, message, duration_ms)
                    VALUES (%s, %s, %s, %s, %s, %s)""", (document_id, job_id, stage, status, message, duration_ms))


def set_progress(conn, document_id, stage: str, done: int | None, total: int | None) -> None:
    conn.execute("""UPDATE documents SET stage = %s, pages_done = COALESCE(%s, pages_done),
                    pages_total = COALESCE(%s, pages_total), updated_at = now() WHERE id = %s""",
                 (stage, done, total, document_id))


# ---------- invoices ----------

def _columns(ex: Extraction) -> dict[str, Any]:
    g = ex.get
    return {
        "invoice_number": g("invoice_number"), "invoice_number_norm": normalize_invoice_number(g("invoice_number")),
        "invoice_date": g("invoice_date"), "supplier_name": g("supplier_name"),
        "supplier_norm": normalize_name(g("supplier_name")), "customer_name": g("customer_name"),
        "customer_norm": normalize_name(g("customer_name")), "subtotal": g("subtotal"), "tax": g("tax"),
        "total": g("total"), "currency": g("currency"),
    }


def _search_text(ex: Extraction, filename: str) -> str:
    parts = [str(ex.get(f) or "") for f in FIELDS] + [li.description or "" for li in ex.line_items] + [filename]
    return " ".join(p for p in parts if p)


def save_result(conn, doc: dict, result: Result) -> list[str]:
    """Replace the document's pages and invoices with a new processing result."""
    doc_id = doc["id"]
    # numbers of the invoices being replaced: their former partners must be re-checked too
    old_numbers = [r["invoice_number_norm"] for r in conn.execute(
        "SELECT invoice_number_norm FROM invoices WHERE document_id = %s AND invoice_number_norm IS NOT NULL",
        (doc_id,)).fetchall()]
    conn.execute("DELETE FROM pages WHERE document_id = %s", (doc_id,))
    conn.execute("DELETE FROM invoices WHERE document_id = %s", (doc_id,))
    conn.execute("DELETE FROM chunks WHERE document_id = %s", (doc_id,))
    with conn.cursor() as cur:
        cur.executemany(
            """INSERT INTO pages (document_id, page_no, text, method, ocr_confidence, sheet_name, error)
               VALUES (%s, %s, %s, %s, %s, %s, %s)""",
            [(doc_id, p.page_no, p.text.replace("\x00", ""), p.method, p.ocr_confidence, p.sheet_name, p.error)
             for p in result.pages])
    ids = []
    for seq, seg in enumerate(result.segments, start=1):
        cols = _columns(seg.extraction)
        row = conn.execute(
            f"""INSERT INTO invoices (document_id, seq, page_from, page_to, sheet_name, row_from, row_to,
                    {", ".join(cols)}, data, extractor, ocr_confidence, search_text)
                VALUES (%s, %s, %s, %s, %s, %s, %s, {", ".join(["%s"] * len(cols))}, %s, %s, %s, %s)
                RETURNING id""",
            (doc_id, seq, seg.page_from, seg.page_to, seg.sheet_name, seg.row_from, seg.row_to,
             *cols.values(), Jsonb(seg.extraction.to_json()), seg.extraction.extractor, seg.ocr_confidence,
             _search_text(seg.extraction, doc["filename"]))).fetchone()
        ids.append(str(row["id"]))
    conn.execute("""UPDATE documents SET pages_total = %s, pages_done = %s, notes = %s, kind = %s,
                    updated_at = now() WHERE id = %s""",
                 (len(result.pages), len(result.pages), Jsonb(result.notes), result.kind, doc_id))
    revalidate(conn, ids, extra_numbers=old_numbers)
    return ids


def _invoice_rows(conn, where: str, params) -> list[dict]:
    return conn.execute(
        f"""SELECT i.*, d.filename, d.kind AS doc_kind FROM invoices i JOIN documents d ON d.id = i.document_id
            WHERE {where}""", params).fetchall()


def revalidate(conn, invoice_ids: list[str], extra_numbers: list[str] | None = None) -> None:
    """Re-run validation and cross-checks for these invoices and every invoice that shares a number."""
    if not invoice_ids and not extra_numbers:
        return
    rows = _invoice_rows(conn, "i.id = ANY(%s::uuid[])", (invoice_ids,)) if invoice_ids else []
    numbers = {r["invoice_number_norm"] for r in rows if r["invoice_number_norm"]} | set(extra_numbers or [])
    # Two files with the same invoice saved at the same moment must see each other:
    # lock each number (in a fixed order, so two workers can't deadlock) before reading its peers.
    for n in sorted(numbers):
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (n,))
    peers = _invoice_rows(conn, "i.invoice_number_norm = ANY(%s)", (list(numbers),)) if numbers else []
    by_id = {str(r["id"]): r for r in rows + peers}
    groups: dict[str, list[dict]] = {}
    for r in peers:
        groups.setdefault(r["invoice_number_norm"], []).append(r)
    for inv_id, row in by_id.items():
        ex = Extraction.from_json(row["data"])
        issues = validate(ex)
        if row["invoice_number_norm"]:
            cur = {**row, "invoice_number": row["invoice_number"]}
            issues += crosscheck.compare(cur, groups.get(row["invoice_number_norm"], []))
        conn.execute("DELETE FROM validation_issues WHERE invoice_id = %s", (inv_id,))
        if issues:
            with conn.cursor() as c:
                c.executemany(
                    """INSERT INTO validation_issues (invoice_id, document_id, code, severity, field, message, details)
                       VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                    [(inv_id, row["document_id"], i["code"], i["severity"], i["field"], i["message"],
                      Jsonb(i["details"]) if i["details"] else None) for i in issues])
        errors = sum(i["severity"] == "error" for i in issues)
        warnings = sum(i["severity"] == "warning" for i in issues)
        status = row["review_status"]
        if status not in ("approved", "rejected"):
            status = "needs_review" if needs_review(issues) else "auto_approved"
        conn.execute("""UPDATE invoices SET error_count = %s, warning_count = %s, review_status = %s,
                        updated_at = now() WHERE id = %s""", (errors, warnings, status, inv_id))


# ---------- chunks for semantic search ----------

def build_chunks(conn, doc_id) -> int:
    pages = conn.execute("SELECT page_no, text FROM pages WHERE document_id = %s AND text <> '' ORDER BY page_no",
                         (doc_id,)).fetchall()
    invs = conn.execute("""SELECT id, page_from, page_to, invoice_number, invoice_date, supplier_name, customer_name,
                                  total, currency, data FROM invoices WHERE document_id = %s ORDER BY seq""",
                        (doc_id,)).fetchall()
    page_owner = {}
    for inv in invs:
        if inv["page_from"]:
            for p in range(inv["page_from"], (inv["page_to"] or inv["page_from"]) + 1):
                page_owner[p] = inv["id"]
    items: list[tuple[Any, int | None, str]] = []
    embed_as: list[str] = []          # what is embedded; usually the stored text itself
    for p in pages:
        text = " ".join(p["text"].split())
        for start in range(0, max(len(text), 1), 700):
            piece = text[max(0, start - 100): start + 800]
            if piece.strip():
                items.append((page_owner.get(p["page_no"]), p["page_no"], piece))
                embed_as.append(piece)
    for inv in invs:
        lines = ", ".join(li.get("description") or "" for li in (inv["data"].get("line_items") or [])[:20])
        summary = (f"Invoice {inv['invoice_number'] or '(no number)'} from {inv['supplier_name'] or 'unknown supplier'} "
                   f"to {inv['customer_name'] or 'unknown customer'}, dated {inv['invoice_date'] or 'unknown'}, "
                   f"total {inv['total'] if inv['total'] is not None else 'unknown'} {inv['currency'] or ''}. Items: {lines}")
        items.append((inv["id"], inv["page_from"], summary))
        embed_as.append(summary)
        # one short chunk per distinct item, so a search for a product lands on the invoice that lists it
        seen = set()
        for li in (inv["data"].get("line_items") or [])[:40]:
            desc = (li.get("description") or "").strip()
            if len(desc) < 3 or desc.lower() in seen:
                continue
            seen.add(desc.lower())
            items.append((inv["id"], inv["page_from"],
                          f"{desc} (line item on invoice {inv['invoice_number'] or '(no number)'} "
                          f"from {inv['supplier_name'] or 'unknown supplier'})"))
            embed_as.append(desc)     # the item's meaning; the same item on 500 invoices is embedded once
    vecs = embeddings.embed_passages(embed_as)
    conn.execute("DELETE FROM chunks WHERE document_id = %s", (doc_id,))
    with conn.cursor() as c:
        c.executemany("INSERT INTO chunks (document_id, invoice_id, page_no, text, embedding) VALUES (%s, %s, %s, %s, %s::vector)",
                      [(doc_id, inv_id, pno, text, embeddings.to_pg(v)) for (inv_id, pno, text), v in zip(items, vecs)])
    return len(items)


# ---------- deleting ----------

def delete_document(conn, doc_id) -> str | None:
    """Delete a document and everything extracted from it; re-check the invoices it was compared with.
    Returns the stored file's path (for the caller to remove after commit), or None if not found."""
    row = conn.execute("SELECT storage_path FROM documents WHERE id = %s", (doc_id,)).fetchone()
    if not row:
        return None
    numbers = [r["invoice_number_norm"] for r in conn.execute(
        "SELECT invoice_number_norm FROM invoices WHERE document_id = %s AND invoice_number_norm IS NOT NULL",
        (doc_id,)).fetchall()]
    conn.execute("DELETE FROM documents WHERE id = %s", (doc_id,))
    revalidate(conn, [], extra_numbers=numbers)      # its duplicates are no longer duplicates
    return row["storage_path"]


# ---------- reading ----------

def invoice_detail(conn, invoice_id) -> dict | None:
    rows = _invoice_rows(conn, "i.id = %s", (invoice_id,))
    if not rows:
        return None
    r = rows[0]
    ex = Extraction.from_json(r["data"])
    issues = conn.execute("""SELECT code, severity, field, message, details FROM validation_issues
                             WHERE invoice_id = %s ORDER BY CASE severity WHEN 'error' THEN 0 WHEN 'warning' THEN 1 ELSE 2 END, id""",
                          (invoice_id,)).fetchall()
    corrections = conn.execute("""SELECT field, old_value, new_value, reason, corrected_by, created_at
                                  FROM corrections WHERE invoice_id = %s ORDER BY id""", (invoice_id,)).fetchall()
    return {
        "id": str(r["id"]), "document_id": str(r["document_id"]), "filename": r["filename"],
        "seq": r["seq"], "page_from": r["page_from"], "page_to": r["page_to"], "sheet_name": r["sheet_name"],
        "row_from": r["row_from"], "row_to": r["row_to"],
        "review_status": r["review_status"], "extractor": r["extractor"], "ocr_confidence": r["ocr_confidence"],
        "invoice": ex.flat(),
        "fields": {k: v.to_json() for k, v in ex.fields.items()},
        "notes": ex.notes, "ai_usage": ex.usage,
        "issues": issues, "corrections": corrections,
        "updated_at": r["updated_at"],
    }


# ---------- corrections ----------

class CorrectionError(ValueError):
    pass


def _parse_value(field: str, value):
    if value in (None, ""):
        return None
    if field in AMOUNT_FIELDS:
        v = parse_amount(value)
        if v is None:
            raise CorrectionError(f"'{value}' is not a valid amount for {field}")
        return v
    if field == "invoice_date":
        d, _ = parse_date(value) if not isinstance(value, date) else (value, False)
        if d is None:
            raise CorrectionError(f"'{value}' is not a valid date (use YYYY-MM-DD)")
        return d
    if field == "currency":
        v = str(value).strip().upper()
        if len(v) != 3 or not v.isalpha():
            raise CorrectionError("currency must be a 3-letter ISO code such as USD")
        return v
    v = str(value).strip()
    if len(v) > 200:
        raise CorrectionError(f"{field} is too long")
    return v


def _js(v):
    if isinstance(v, Decimal):
        return str(v)
    if isinstance(v, date):
        return v.isoformat()
    return v


def apply_correction(conn, invoice_id, fields: dict[str, Any], line_items: list[dict] | None,
                     reason: str | None, user: str | None) -> dict:
    row = conn.execute("SELECT * FROM invoices WHERE id = %s FOR UPDATE", (invoice_id,)).fetchone()
    if not row:
        raise LookupError("invoice not found")
    ex = Extraction.from_json(row["data"])
    old_number = row["invoice_number_norm"]
    for name, raw in fields.items():
        if name not in FIELDS:
            raise CorrectionError(f"unknown field '{name}'")
        new = _parse_value(name, raw)
        old = ex.fields[name].value
        if new == old:
            continue
        ex.fields[name] = FieldValue(new, 1.0, None, "manual", "corrected by a reviewer")
        conn.execute("""INSERT INTO corrections (invoice_id, field, old_value, new_value, reason, corrected_by)
                        VALUES (%s, %s, %s, %s, %s, %s)""",
                     (invoice_id, name, Jsonb(_js(old)), Jsonb(_js(new)), reason, user))
    if line_items is not None:
        new_items = []
        for li in line_items:
            new_items.append(LineItem(
                description=(str(li.get("description") or "").strip() or None),
                quantity=_parse_value("subtotal", li.get("quantity")) if li.get("quantity") not in (None, "") else None,
                unit_price=_parse_value("subtotal", li.get("unit_price")) if li.get("unit_price") not in (None, "") else None,
                amount=_parse_value("subtotal", li.get("amount")) if li.get("amount") not in (None, "") else None,
                evidence="entered by a reviewer"))
        conn.execute("""INSERT INTO corrections (invoice_id, field, old_value, new_value, reason, corrected_by)
                        VALUES (%s, 'line_items', %s, %s, %s, %s)""",
                     (invoice_id, Jsonb([li.to_json() for li in ex.line_items]),
                      Jsonb([li.to_json() for li in new_items]), reason, user))
        ex.line_items = new_items
    cols = _columns(ex)
    doc = conn.execute("SELECT filename FROM documents WHERE id = %s", (row["document_id"],)).fetchone()
    conn.execute(
        f"""UPDATE invoices SET {", ".join(f"{k} = %s" for k in cols)}, data = %s, search_text = %s,
            review_status = CASE WHEN review_status = 'rejected' THEN 'rejected' ELSE 'needs_review' END,
            updated_at = now() WHERE id = %s""",
        (*cols.values(), Jsonb(ex.to_json()), _search_text(ex, doc["filename"]), invoice_id))
    revalidate(conn, [str(invoice_id)], extra_numbers=[old_number] if old_number else None)
    return invoice_detail(conn, invoice_id)


def set_review(conn, invoice_id, status: str, user: str | None, reason: str | None) -> dict | None:
    row = conn.execute("SELECT review_status FROM invoices WHERE id = %s FOR UPDATE", (invoice_id,)).fetchone()
    if not row:
        return None
    conn.execute("UPDATE invoices SET review_status = %s, updated_at = now() WHERE id = %s", (status, invoice_id))
    conn.execute("""INSERT INTO corrections (invoice_id, field, old_value, new_value, reason, corrected_by)
                    VALUES (%s, 'review_status', %s, %s, %s, %s)""",
                 (invoice_id, Jsonb(row["review_status"]), Jsonb(status), reason, user))
    return invoice_detail(conn, invoice_id)


def jdump(v) -> str:
    return json.dumps(v, default=_js)


__all__ = ["create_document", "event", "set_progress", "save_result", "revalidate", "build_chunks",
           "invoice_detail", "apply_correction", "delete_document", "set_review", "CorrectionError", "psycopg"]
