"""Finding documents and invoices.

- Filtering: invoices by supplier, customer, date range, amount range, currency,
  review status, issue type and free text (number, names, line items).
- Keyword search: PostgreSQL full-text search over every page's text.
- Semantic search: nearest neighbours in pgvector, so "laptop repairs" finds
  "notebook servicing" even with no shared word.
- Hybrid: both, merged by reciprocal rank fusion.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from . import embeddings

SORTS = {"newest": "i.created_at DESC", "date": "i.invoice_date DESC NULLS LAST", "total": "i.total DESC NULLS LAST",
         "supplier": "i.supplier_name ASC NULLS LAST", "issues": "i.error_count DESC, i.warning_count DESC"}


def filter_invoices(conn, *, q: str | None = None, supplier: str | None = None, customer: str | None = None,
                    currency: str | None = None, date_from: date | None = None, date_to: date | None = None,
                    min_total: Decimal | None = None, max_total: Decimal | None = None,
                    review_status: str | None = None, issue: str | None = None, document_id: str | None = None,
                    sort: str = "newest", limit: int = 50, offset: int = 0) -> dict:
    where, params = ["TRUE"], []
    if q:
        where.append("(i.tsv @@ websearch_to_tsquery('simple', %s) OR i.invoice_number ILIKE %s "
                     "OR i.supplier_name ILIKE %s OR i.customer_name ILIKE %s)")
        like = f"%{q.strip()}%"
        params += [q, like, like, like]
    if supplier:
        where.append("i.supplier_name ILIKE %s"); params.append(f"%{supplier}%")
    if customer:
        where.append("i.customer_name ILIKE %s"); params.append(f"%{customer}%")
    if currency:
        where.append("i.currency = %s"); params.append(currency.upper())
    if date_from:
        where.append("i.invoice_date >= %s"); params.append(date_from)
    if date_to:
        where.append("i.invoice_date <= %s"); params.append(date_to)
    if min_total is not None:
        where.append("i.total >= %s"); params.append(min_total)
    if max_total is not None:
        where.append("i.total <= %s"); params.append(max_total)
    if review_status:
        where.append("i.review_status = %s"); params.append(review_status)
    if issue:
        where.append("EXISTS (SELECT 1 FROM validation_issues v WHERE v.invoice_id = i.id AND v.code = %s)")
        params.append(issue)
    if document_id:
        where.append("i.document_id = %s"); params.append(document_id)
    w = " AND ".join(where)
    total = conn.execute(f"SELECT count(*) AS n FROM invoices i WHERE {w}", params).fetchone()["n"]
    rows = conn.execute(
        f"""SELECT i.id, i.document_id, d.filename, i.seq, i.page_from, i.page_to, i.sheet_name, i.invoice_number,
                   i.invoice_date, i.supplier_name, i.customer_name, i.subtotal, i.tax, i.total, i.currency,
                   i.review_status, i.error_count, i.warning_count, i.extractor, i.updated_at
            FROM invoices i JOIN documents d ON d.id = i.document_id
            WHERE {w} ORDER BY {SORTS.get(sort, SORTS['newest'])}, i.id LIMIT %s OFFSET %s""",
        params + [limit, offset]).fetchall()
    return {"total": total, "items": rows}


def keyword_search(conn, q: str, limit: int = 20) -> list[dict]:
    return conn.execute(
        """SELECT p.document_id, d.filename, p.page_no, i.id AS invoice_id, i.invoice_number, i.supplier_name,
                  ts_rank(p.tsv, query) AS score,
                  ts_headline('simple', p.text, query, 'MaxFragments=2, MaxWords=18, MinWords=6, StartSel=<<, StopSel=>>') AS snippet
           FROM pages p JOIN documents d ON d.id = p.document_id,
                websearch_to_tsquery('simple', %s) AS query
           LEFT JOIN LATERAL (SELECT id, invoice_number, supplier_name FROM invoices
                              WHERE document_id = p.document_id
                                AND page_from IS NOT NULL AND p.page_no BETWEEN page_from AND COALESCE(page_to, page_from)
                              ORDER BY seq LIMIT 1) i ON TRUE
           WHERE p.tsv @@ query
           ORDER BY score DESC, d.created_at DESC LIMIT %s""", (q, limit)).fetchall()


def semantic_search(conn, q: str, limit: int = 20) -> list[dict]:
    vec = embeddings.to_pg(embeddings.embed_query(q))
    rows = conn.execute(
        """SELECT c.document_id, d.filename, c.page_no, c.invoice_id, i.invoice_number, i.supplier_name,
                  1 - (c.embedding <=> %s::vector) AS score, c.text AS snippet
           FROM chunks c JOIN documents d ON d.id = c.document_id
           LEFT JOIN invoices i ON i.id = c.invoice_id
           ORDER BY c.embedding <=> %s::vector LIMIT %s""", (vec, vec, limit * 3)).fetchall()
    seen, out = set(), []
    for r in rows:                     # one hit per invoice/page, best first
        key = (r["document_id"], r["invoice_id"] or r["page_no"])
        if key in seen:
            continue
        seen.add(key)
        r["snippet"] = r["snippet"][:300]
        out.append(r)
        if len(out) == limit:
            break
    return out


def hybrid_search(conn, q: str, limit: int = 20) -> list[dict]:
    """Reciprocal rank fusion: a result ranked high by either method rises to the top."""
    kw, sem = keyword_search(conn, q, limit * 2), semantic_search(conn, q, limit * 2)
    scores: dict[tuple, float] = {}
    best: dict[tuple, dict] = {}
    methods: dict[tuple, set[str]] = {}
    for results, label in ((kw, "keyword"), (sem, "semantic")):
        seen = set()
        for rank, r in enumerate(results):
            key = (r["document_id"], r["invoice_id"] or r["page_no"])
            if key in seen:                       # several pages of one invoice count once per method
                continue
            seen.add(key)
            scores[key] = scores.get(key, 0.0) + 1.0 / (60 + rank)
            methods.setdefault(key, set()).add(label)
            best.setdefault(key, r)               # keyword first: its snippet highlights the words
    ranked = sorted(scores, key=scores.get, reverse=True)[:limit]
    return [{**best[k], "score": round(scores[k], 5),
             "matched_by": "both" if len(methods[k]) == 2 else next(iter(methods[k]))} for k in ranked]
