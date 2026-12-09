"""Choose and combine extractors for one invoice's text.

- rules: always runs (free, instant, explainable).
- llm:   runs when EXTRACTOR is "llm", or "auto" and Claude is reachable.

When both run, they are merged field by field: agreement raises confidence,
disagreement lowers it and is recorded, so a reviewer sees it.
"""
from __future__ import annotations

from app.config import settings

from . import llm, rules
from .models import AMOUNT_FIELDS, FIELDS, Extraction, FieldValue
from .normalize import normalize_invoice_number, normalize_name


def _same(field: str, a, b) -> bool:
    if field in AMOUNT_FIELDS:
        return abs(a - b) <= 0.01
    if field == "invoice_number":
        return normalize_invoice_number(a) == normalize_invoice_number(b)
    if field in ("supplier_name", "customer_name"):
        return normalize_name(a) == normalize_name(b)
    return a == b


def merge(ai: Extraction, rb: Extraction) -> Extraction:
    out = Extraction(extractor="llm+rules", notes=list(ai.notes), usage=ai.usage)
    for f in FIELDS:
        a, r = ai.fields[f], rb.fields[f]
        if a.value is not None and r.value is not None:
            if _same(f, a.value, r.value):
                out.fields[f] = FieldValue(a.value, min(0.99, max(a.confidence, r.confidence) + 0.03),
                                           a.evidence, "llm", a.note)
            else:
                out.fields[f] = FieldValue(a.value, a.confidence * 0.75, a.evidence, "llm",
                                           f"rules read {r.value!s} instead")
        elif a.value is not None:
            out.fields[f] = a
        elif r.value is not None:
            out.fields[f] = FieldValue(r.value, r.confidence * 0.8, r.evidence, "rules",
                                       "found by rules only; the AI returned no value")
        else:
            out.fields[f] = FieldValue()
    out.line_items = ai.line_items or rb.line_items
    return out


def extract_invoice(text: str, ocr_confidence: float | None = None, mode: str | None = None,
                    client=None) -> Extraction:
    mode = mode or settings.extractor
    rb = rules.extract(text, ocr_confidence)
    if mode == "rules":
        return rb
    try:
        ai = llm.extract(text, settings.llm_model, settings.llm_effort, settings.llm_max_chars,
                         settings.llm_fallbacks, client=client)
    except llm.LLMUnavailable as e:
        if mode == "llm":
            raise
        rb.notes.append(f"AI extraction skipped: {e}. Rules were used.")
        return rb
    if ocr_confidence is not None and ocr_confidence < 60:
        for fv in ai.fields.values():
            fv.confidence *= 0.85
    return merge(ai, rb)
