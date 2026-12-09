"""Checks on one extracted invoice. Arithmetic is always checked in code, never by the AI.

Each issue has a code, a severity and a plain-English message:
- error:   the record is wrong or incomplete; it must be reviewed
- warning: the record may be wrong; it is flagged for review
- info:    worth knowing, no action needed
"""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from extraction.models import FIELDS, REQUIRED_FIELDS, Extraction

TOL = Decimal("0.02")          # rounding tolerance for sums
LOW_CONFIDENCE = 0.6
LABELS = {"invoice_number": "Invoice number", "invoice_date": "Invoice date", "supplier_name": "Supplier",
          "customer_name": "Customer", "subtotal": "Subtotal", "tax": "Tax", "total": "Total",
          "currency": "Currency"}


def issue(code: str, severity: str, message: str, field: str | None = None, **details) -> dict:
    return {"code": code, "severity": severity, "field": field, "message": message, "details": details or None}


def _money(v: Decimal) -> str:
    return f"{v:,.2f}"


def validate(ex: Extraction, today: date | None = None) -> list[dict]:
    today = today or date.today()
    out: list[dict] = []
    f = ex.fields

    for name in FIELDS:
        fv = f[name]
        if fv.value is None:
            sev = "error" if name in REQUIRED_FIELDS else "warning"
            out.append(issue("missing_field", sev, f"{LABELS[name]} was not found in the document.", name))
        elif fv.source != "manual" and fv.confidence < LOW_CONFIDENCE:
            out.append(issue("low_confidence", "warning",
                             f"{LABELS[name]} was read with low confidence ({fv.confidence:.0%}). Please check it.",
                             name, confidence=round(fv.confidence, 2)))
        if fv.note and "ambiguous" in fv.note and fv.source != "manual":
            out.append(issue("ambiguous_date", "warning",
                             "The day and month could be either way round (for example 03/04). Please confirm the date.", name))

    sub, tax, tot = f["subtotal"].value, f["tax"].value, f["total"].value
    for name, v in (("subtotal", sub), ("tax", tax), ("total", tot)):
        if v is not None and v < 0:
            out.append(issue("negative_amount", "warning",
                             f"{LABELS[name]} is negative ({_money(v)}). This is only expected on a credit note.", name))
    if tot is not None and tot == 0:
        out.append(issue("zero_total", "error", "Total is zero.", "total"))
    if sub is not None and tax is not None and sub > 0:
        if tax > sub:
            out.append(issue("tax_exceeds_subtotal", "error",
                             f"Tax ({_money(tax)}) is larger than the subtotal ({_money(sub)}).", "tax"))
        elif tax / sub > Decimal("0.35"):
            out.append(issue("unusual_tax_rate", "warning",
                             f"Tax is {tax / sub:.0%} of the subtotal, which is unusually high.", "tax"))

    if sub is not None and tot is not None:
        expected = sub + (tax or Decimal("0"))
        if abs(expected - tot) > TOL:
            what = "Subtotal + tax" if tax is not None else "Subtotal"
            out.append(issue("total_mismatch", "error",
                             f"{what} = {_money(expected)}, but the total says {_money(tot)} "
                             f"(difference {_money(tot - expected)}).", "total",
                             expected=str(expected), actual=str(tot)))

    amounts = [li.amount for li in ex.line_items if li.amount is not None]
    if amounts:
        s = sum(amounts, Decimal("0"))
        target, label = (sub, "subtotal") if sub is not None else ((tot, "total") if tax in (None, 0) and tot is not None else (None, None))
        if target is not None and abs(s - target) > TOL:
            out.append(issue("line_items_mismatch", "error",
                             f"Line items add up to {_money(s)}, but the {label} is {_money(target)} "
                             f"(difference {_money(target - s)}).", label, line_sum=str(s), expected=str(target)))
    for i, li in enumerate(ex.line_items, start=1):
        if li.quantity is not None and li.unit_price is not None and li.amount is not None:
            if abs(li.quantity * li.unit_price - li.amount) > TOL:
                out.append(issue("line_amount_mismatch", "warning",
                                 f"Line {i}: {li.quantity:g} × {_money(li.unit_price)} = "
                                 f"{_money(li.quantity * li.unit_price)}, but the line amount is {_money(li.amount)}.",
                                 "line_items", line=i))

    d = f["invoice_date"].value
    if d is not None:
        if d > today + timedelta(days=1):
            out.append(issue("future_date", "warning", f"Invoice date {d.isoformat()} is in the future.", "invoice_date"))
        elif d < today - timedelta(days=365 * 5):
            out.append(issue("old_date", "warning", f"Invoice date {d.isoformat()} is more than 5 years ago.", "invoice_date"))
    return out


def needs_review(issues: list[dict]) -> bool:
    return any(i["severity"] in ("error", "warning") for i in issues)
