"""Duplicates and cross-verification between invoices from different files or pages.

Two records are about the same invoice when their invoice numbers match after
normalising, and their suppliers match (or one supplier is unknown).
- same values, same kind of source (PDF vs PDF, scan vs PDF) -> duplicate_invoice
- same values, PDF/image vs spreadsheet                        -> cross_verified (info)
- any differing value                                          -> cross_check_mismatch
"""
from __future__ import annotations

from decimal import Decimal

from rapidfuzz import fuzz

from .rules import issue

COMPARED = [("invoice_date", "date"), ("total", "total"), ("subtotal", "subtotal"), ("tax", "tax"),
            ("currency", "currency"), ("customer_norm", "customer")]


def source_kind(doc_kind: str) -> str:
    return "spreadsheet" if doc_kind in ("spreadsheet", "csv") else "document"


def _where(o: dict) -> str:
    loc = f"pages {o['page_from']}-{o['page_to']}" if o.get("page_from") and o.get("page_to") != o.get("page_from") \
        else (f"page {o['page_from']}" if o.get("page_from") else (f"sheet '{o['sheet_name']}'" if o.get("sheet_name") else ""))
    return f"{o['filename']}" + (f" ({loc})" if loc else "")


def _differs(a, b) -> bool:
    if a is None or b is None:
        return False
    if isinstance(a, (Decimal, int, float)) and isinstance(b, (Decimal, int, float)):
        return abs(Decimal(str(a)) - Decimal(str(b))) > Decimal("0.01")
    if isinstance(a, str) and isinstance(b, str):
        return fuzz.ratio(a, b) < 90
    return a != b


def compare(cur: dict, others: list[dict]) -> list[dict]:
    """`cur` and each of `others` are invoice rows with the columns used below."""
    out = []
    for o in others:
        if o["id"] == cur["id"]:
            continue
        if cur.get("supplier_norm") and o.get("supplier_norm") and fuzz.ratio(cur["supplier_norm"], o["supplier_norm"]) < 85:
            continue
        diffs = {label: (str(cur[col]), str(o[col])) for col, label in COMPARED if _differs(cur.get(col), o.get(col))}
        cross = source_kind(cur["doc_kind"]) != source_kind(o["doc_kind"])
        ref = {"other_invoice_id": str(o["id"]), "other_document_id": str(o["document_id"]), "other": _where(o)}
        if diffs:
            text = "; ".join(f"{k} {a} here vs {b} there" for k, (a, b) in diffs.items())
            out.append(issue("cross_check_mismatch", "error",
                             f"Invoice {cur['invoice_number']} also appears in {_where(o)} with different values: {text}.",
                             None, differences={k: {"here": a, "there": b} for k, (a, b) in diffs.items()}, **ref))
        elif cross:
            out.append(issue("cross_verified", "info",
                             f"Matches {_where(o)}: same date, amounts and currency.", None, **ref))
        else:
            out.append(issue("duplicate_invoice", "error",
                             f"Possible duplicate: invoice {cur['invoice_number']} from the same supplier is already in {_where(o)}.",
                             "invoice_number", **ref))
    return out
