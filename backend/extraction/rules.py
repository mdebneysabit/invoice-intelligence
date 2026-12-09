"""Rule-based invoice extraction: label patterns over the document's text lines.

It is free, fast and fully explainable, so it runs on every document: alone
when no AI is configured, and as a cross-check next to the AI otherwise.
Every value it returns is copied from a line of the document (the evidence).
"""
from __future__ import annotations

import re
from decimal import Decimal

from .models import Extraction, FieldValue, LineItem
from .normalize import detect_currency, money_spans, money_tokens, parse_date

SEP = r"\s*[:#.\-–]*\s*"

INV_LABEL = re.compile(
    r"\b(?:tax\s+)?(?:invoice|inv|bill|receipt|document)\s*(?:no\.?|nr\.?|number|num\.?|#|id|ref(?:erence)?)" + SEP
    + r"|^\s*invoice\s*[:#]\s*", re.I)
INV_VALUE = re.compile(r"[A-Z0-9][A-Z0-9\-/_.]*\d[A-Z0-9\-/_.]*", re.I)

DATE_LABELS = [
    (re.compile(r"\b(?:invoice|bill|billing|issue)\s*date\b|\bdate\s*of\s*(?:issue|invoice)\b|\bissued(?:\s*on)?\b|\bdated\b", re.I), 0.92),
    (re.compile(r"\bdate\b", re.I), 0.8),
]
DATE_EXCLUDE = re.compile(r"\b(due|delivery|deliver|ship|shipping|order|period|print|payment|supply|expiry|valid)\b", re.I)

SUPPLIER_LABEL = re.compile(r"(?:^|\s{2,})\s*(?:from|supplier|vendor|seller|sold\s*by|billed\s*by|issued\s*by|payee)\b" + SEP + r"(.*)$", re.I)
CUSTOMER_LABEL = re.compile(r"(?:^|\s{2,})\s*(?:bill(?:ed)?\s*to|invoice\s*to|sold\s*to|customer(?:\s*name)?|client(?:\s*name)?|buyer|recipient)\b" + SEP + r"(.*)$", re.I)
OTHER_LABEL = re.compile(r"\b(ship\s*to|from|bill(?:ed)?\s*to|invoice\s*(?:no|number|date|#)|date|customer|supplier|vendor)\b\s*:", re.I)

SUBTOTAL = re.compile(r"\b(sub\s*-?\s*total|net\s*(?:amount|total|value)|total\s*(?:before|excl(?:uding|\.)?|ex\.?)\s*(?:tax|vat|gst)|taxable\s*(?:amount|value)|amount\s*before\s*tax)\b", re.I)
TAX = re.compile(r"\b(vat|gst|igst|cgst|sgst|hst|tax|sales\s*tax)\b", re.I)
TAX_EXCLUDE = re.compile(r"\b(tax\s*(id|no|number|invoice|reg\w*|code|rate\s*:)|vat\s*(no|number|reg\w*|id)|gstin|tin|bin|excl\w*|incl\w*|before|ex\.)\b|sub\s*-?\s*total|\btotal\b(?!\s*(tax|vat|gst))", re.I)
TOTAL_STRONG = re.compile(r"\b(grand\s*total|total\s*(?:amount\s*)?due|amount\s*due|balance\s*due|total\s*payable|amount\s*payable|invoice\s*total|total\s*amount|total\s*\(?incl\w*|total\s*\(?[A-Z]{3}\)?\s*$)", re.I)
TOTAL_PLAIN = re.compile(r"^\s*total\b(?!\s*(tax|vat|gst|excl|before|qty|quantity|items|hours|units))", re.I)

ITEM_HEADER = re.compile(r"\b(description|item|product|service|particulars|details)\b", re.I)
ITEM_HEADER_NUM = re.compile(r"\b(qty|quantity|hrs|hours|units|amount|price|rate|total)\b", re.I)
# OCR swaps O/0 and I/l/1 easily; in an ID next to digits or letters the reading is uncertain.
OCR_LOOKALIKE = re.compile(r"[OoIl](?=\d)|(?<=\d)[OoIl]|(?<=[A-Za-z])[01]|[01](?=[A-Za-z])")
TITLE_WORDS = re.compile(r"^\s*(tax\s+)?(invoice|receipt|bill|statement|credit\s+note|page\s+\d+)\b", re.I)


PAGE_BREAK = "[[page break]]"


def _lines(text: str) -> list[str]:
    return [ln.strip() for ln in (text or "").replace("\f", f"\n{PAGE_BREAK}\n").splitlines()]


def _next_nonempty(lines: list[str], i: int, limit: int = 3) -> tuple[int, str] | None:
    for j in range(i + 1, min(len(lines), i + 1 + limit)):
        if lines[j]:
            return j, lines[j]
    return None


def _clip_value(value: str) -> str:
    """Cut a value where a second column or another label starts."""
    value = re.split(r"\s{3,}|\t", value.strip())[0]
    m = OTHER_LABEL.search(value)
    if m and m.start() > 0:
        value = value[: m.start()]
    return value.strip(" :,-–")


def find_invoice_number(text: str) -> tuple[str | None, str | None]:
    lines = _lines(text)
    for i, line in enumerate(lines):
        m = INV_LABEL.search(line)
        if not m or re.search(r"\bdate\b", line[m.start():m.end()], re.I):
            continue
        rest = line[m.end():]
        v = INV_VALUE.search(rest)
        if v and v.start() < 6:
            return v.group(0).strip(".-/"), line
        nxt = _next_nonempty(lines, i, 2)
        if nxt and not rest.strip():
            v = INV_VALUE.match(nxt[1])
            if v:
                return v.group(0).strip(".-/"), f"{line} {nxt[1]}"
    return None, None


def _find_date(lines: list[str]) -> FieldValue:
    for rx, conf in DATE_LABELS:
        for i, line in enumerate(lines):
            m = rx.search(line)
            if not m or DATE_EXCLUDE.search(line[: m.end() + 3]):
                continue
            candidates = [(line[m.end():], line)]
            nxt = _next_nonempty(lines, i, 2)
            if nxt:
                candidates.append((nxt[1], f"{line} {nxt[1]}"))
            for candidate, ev in candidates:
                d, ambiguous = parse_date(candidate)
                if d:
                    return FieldValue(d, conf - (0.25 if ambiguous else 0), ev, "rules",
                                      "day/month order is ambiguous; read as day first" if ambiguous else None)
    return FieldValue()


def _labelled_party(lines: list[str], rx: re.Pattern) -> FieldValue:
    for i, line in enumerate(lines):
        m = rx.search(line)
        if not m:
            continue
        value = _clip_value(m.group(1))
        ev = line
        if not re.search(r"[A-Za-z]{2}", value):
            nxt = _next_nonempty(lines, i, 2)
            if not nxt:
                continue
            value, ev = _clip_value(nxt[1]), f"{line} {nxt[1]}"
        if re.search(r"[A-Za-z]{2}", value) and len(value) <= 120:
            return FieldValue(value, 0.88, ev, "rules")
    return FieldValue()


def _top_company(lines: list[str]) -> FieldValue:
    """No 'From:' label: the supplier is usually the first name-like line on the page."""
    for line in [ln for ln in lines if ln][:6]:
        # OCR may put page-edge marks before the heading: use the longest column of the line
        value = max(re.split(r"\s{3,}|\t", line), key=len).strip(" |:,-–‘’'\"")
        if TITLE_WORDS.match(value) or INV_LABEL.search(line) or parse_date(line)[0] or \
                re.search(r"\b(invoice|receipt|bill)\b", value, re.I):
            continue
        if len(re.findall(r"[A-Za-z]", value)) < 4 or len(re.findall(r"\d", value)) > 4:
            continue
        if re.search(r"@|www\.|https?:|\b(street|st\.|road|rd\.|avenue|ave|suite|floor|phone|tel|email)\b", value, re.I):
            continue
        # 0.65: right on every heading-style layout tested, but still marked as a heading guess
        return FieldValue(value, 0.65, line, "rules", "no supplier label; taken from the document heading")
    return FieldValue()


def _amount_on(lines: list[str], i: int) -> tuple[str, Decimal] | None:
    toks = money_tokens(lines[i])
    if toks:
        return toks[-1]
    nxt = _next_nonempty(lines, i, 1)
    if nxt:
        toks = money_tokens(nxt[1])
        if toks and len(nxt[1]) < 30:
            return toks[-1]
    return None


def _find_amounts(lines: list[str]) -> dict[str, FieldValue]:
    out = {"subtotal": FieldValue(), "tax": FieldValue(), "total": FieldValue()}
    tax_lines: list[tuple[str, Decimal]] = []
    strong_total = plain_total = None
    for i, line in enumerate(lines):
        if not line:
            continue
        if SUBTOTAL.search(line):
            hit = _amount_on(lines, i)
            if hit:
                out["subtotal"] = FieldValue(hit[1], 0.9, line, "rules")
            continue
        if TOTAL_STRONG.search(line):
            hit = _amount_on(lines, i)
            if hit:
                strong_total = (hit, line)
            continue
        if TOTAL_PLAIN.search(line):
            hit = _amount_on(lines, i)
            if hit:
                plain_total = (hit, line)
            continue
        if TAX.search(line) and not TAX_EXCLUDE.search(line):
            hit = _amount_on(lines, i)
            if hit and not ITEM_HEADER.search(line):
                tax_lines.append((line, hit[1]))
    if tax_lines:
        if len(tax_lines) == 1:
            out["tax"] = FieldValue(tax_lines[0][1], 0.88, tax_lines[0][0], "rules")
        else:
            out["tax"] = FieldValue(sum((v for _, v in tax_lines), Decimal("0")), 0.7,
                                    " | ".join(ln for ln, _ in tax_lines), "rules", "sum of several tax lines")
    if strong_total:
        out["total"] = FieldValue(strong_total[0][1], 0.92, strong_total[1], "rules")
    elif plain_total:
        out["total"] = FieldValue(plain_total[0][1], 0.85, plain_total[1], "rules")
    return out


PAGE_FURNITURE = re.compile(r"^\s*page\s*\d+\s*(of|/)\s*\d+|\(continued\)|continued\b", re.I)


def _is_total_line(line: str) -> bool:
    return bool(SUBTOTAL.search(line) or TOTAL_STRONG.search(line) or TOTAL_PLAIN.search(line) or (
        TAX.search(line) and not TAX_EXCLUDE.search(line) and len(money_tokens(line)) <= 1))


def _line_items(lines: list[str]) -> list[LineItem]:
    """Rows between a table header (Description ... Qty/Amount) and the totals.
    A multi-page invoice repeats the header on each page; each one restarts the table."""
    items: list[LineItem] = []
    in_table = False
    last_was_item = False
    for line in lines:
        if not line:
            continue
        if line == PAGE_BREAK:                     # the next page's letterhead is not part of the table
            in_table, last_was_item = False, False
            continue
        if ITEM_HEADER.search(line) and ITEM_HEADER_NUM.search(line) and not money_tokens(line):
            in_table, last_was_item = True, False
            continue
        if not in_table:
            continue
        if _is_total_line(line):
            in_table, last_was_item = False, False
            continue
        if PAGE_FURNITURE.search(line) or INV_LABEL.search(line) or DATE_LABELS[0][0].search(line) \
                or re.match(r"^\s*(due\s*)?date\b", line, re.I):
            last_was_item = False
            continue
        spans = money_spans(line)
        toks = [(raw, v) for _, raw, v in spans]
        # the numeric columns are the last 2-3 numbers; anything before them (e.g. "500 sheets") is description
        used = spans[-3:] if len(spans) >= 3 else spans[-2:]
        desc = line[:used[0][0]].strip(" -–|:") if used else line
        if len(toks) >= 2 and re.search(r"[A-Za-z]{2}", desc):
            vals = [v for _, _, v in used]
            qty = vals[-3] if len(vals) >= 3 else (vals[0] if vals[0] == vals[0].to_integral() and vals[0] < 10000 else None)
            unit = vals[-2] if len(vals) >= 3 else None
            items.append(LineItem(desc, qty, unit, vals[-1], line))
            last_was_item = True
        elif last_was_item and not toks and re.search(r"[A-Za-z]{3}", line) and len(line) < 80:
            items[-1].description = f"{items[-1].description} {line}".strip()
            items[-1].evidence = f"{items[-1].evidence} {line}"
        else:
            last_was_item = False
    return items


def extract(text: str, ocr_confidence: float | None = None) -> Extraction:
    lines = _lines(text)
    ex = Extraction(extractor="rules")
    num, ev = find_invoice_number(text)
    if num:
        ex.fields["invoice_number"] = FieldValue(num, 0.92, ev, "rules")
    ex.fields["invoice_date"] = _find_date(lines)
    sup = _labelled_party(lines, SUPPLIER_LABEL)
    ex.fields["supplier_name"] = sup if sup.value else _top_company(lines)
    ex.fields["customer_name"] = _labelled_party(lines, CUSTOMER_LABEL)
    ex.fields.update(_find_amounts(lines))
    cur, cur_ev, cur_conf = detect_currency(text)
    if cur:
        ex.fields["currency"] = FieldValue(cur, cur_conf, cur_ev, "rules",
                                           "only '$' found; assumed USD" if cur_ev == "$" else None)
    ex.line_items = _line_items(lines)
    _consistency_boost(ex)
    if ocr_confidence is not None:
        scale = min(1.0, max(0.3, ocr_confidence / 92))
        for fv in ex.fields.values():
            fv.confidence *= scale
        inv = ex.fields["invoice_number"]
        if inv.value and OCR_LOOKALIKE.search(inv.value):
            inv.confidence = min(inv.confidence, 0.55)
            inv.note = "read by OCR, which can confuse O/0 and I/1 in codes like this; please check"
    return ex


def _consistency_boost(ex: Extraction) -> None:
    """Numbers that add up are very unlikely to be misread, so trust them more."""
    sub, tax, tot = ex.get("subtotal"), ex.get("tax"), ex.get("total")
    if sub is not None and tax is not None and tot is not None and abs(sub + tax - tot) <= Decimal("0.02"):
        for f in ("subtotal", "tax", "total"):
            ex.fields[f].confidence = max(ex.fields[f].confidence, 0.97)
    if ex.line_items and sub is not None:
        s = sum((li.amount for li in ex.line_items if li.amount is not None), Decimal("0"))
        if abs(s - sub) <= Decimal("0.02"):
            ex.fields["subtotal"].confidence = max(ex.fields["subtotal"].confidence, 0.97)
