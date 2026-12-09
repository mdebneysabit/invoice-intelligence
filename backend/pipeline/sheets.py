"""Read XLSX, XLS and CSV files.

Each sheet becomes searchable text. A sheet with recognisable invoice columns
(an invoice register or line-item export) is turned straight into invoice
records: no OCR or AI is needed, because the data is already structured.
A sheet without them (an invoice laid out in Excel) is passed on as text,
like a PDF page.
"""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from rapidfuzz import fuzz, process

from extraction.models import Extraction, FieldValue, LineItem
from extraction.normalize import (CURRENCY_CODES, detect_currency, normalize_invoice_number,
                                  parse_amount, parse_date)

from .detect import CorruptFile
from .readers import Page

ROWS_PER_PAGE = 100

HEADERS = {
    "invoice_number": ["invoice number", "invoice no", "invoice #", "inv no", "invoice id", "invoice", "bill no",
                       "bill number", "document number", "invoice ref", "inv number"],
    "invoice_date": ["invoice date", "date", "inv date", "issue date", "bill date", "document date"],
    "supplier_name": ["supplier", "vendor", "seller", "supplier name", "vendor name", "from", "payee"],
    "customer_name": ["customer", "client", "buyer", "bill to", "customer name", "client name", "sold to"],
    "subtotal": ["subtotal", "sub total", "net amount", "net", "amount before tax", "net total", "taxable amount"],
    "tax": ["tax", "vat", "gst", "tax amount", "vat amount", "sales tax", "tax total", "total tax", "total vat"],
    "total": ["total", "grand total", "total amount", "invoice total", "gross amount", "gross", "gross total", "amount due",
              "invoice amount", "amount payable", "total payable", "total incl vat", "total including tax"],
    "currency": ["currency", "curr", "ccy", "currency code"],
    "description": ["description", "item", "product", "service", "item description", "details", "particulars"],
    "quantity": ["qty", "quantity", "units", "hours"],
    "unit_price": ["unit price", "price", "rate", "unit cost", "price per unit"],
    "line_amount": ["line total", "line amount", "amount", "line value", "extended price"],
}
_CHOICES = [(alias, key) for key, aliases in HEADERS.items() for alias in aliases]


@dataclass
class SheetResult:
    pages: list[Page] = field(default_factory=list)
    table_invoices: list[dict] = field(default_factory=list)   # {"extraction", "sheet_name", "row_from", "row_to", "text"}
    text_sheets: list[dict] = field(default_factory=list)      # {"sheet_name", "text", "page_from", "page_to"}
    notes: list[str] = field(default_factory=list)


def _cell_text(v) -> str:
    if v is None:
        return ""
    if isinstance(v, datetime):
        return v.date().isoformat() if v.time() == datetime.min.time() else v.isoformat(sep=" ")
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, float):
        return f"{v:.2f}" if v != int(v) else str(int(v))
    return str(v).strip()


def _read_rows(path: Path, kind: str, max_rows: int) -> list[tuple[str, list[list]]]:
    ext = path.suffix.lower()
    try:
        if ext == ".xlsx":
            import openpyxl
            wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
            out = []
            for ws in wb.worksheets:
                rows = []
                for i, row in enumerate(ws.iter_rows(values_only=True)):
                    if i >= max_rows:
                        break
                    rows.append(list(row))
                out.append((ws.title, rows))
            wb.close()
            return out
        if ext == ".xls":
            import xlrd
            book = xlrd.open_workbook(str(path))
            out = []
            for sh in book.sheets():
                rows = []
                for r in range(min(sh.nrows, max_rows)):
                    row = []
                    for c in range(sh.ncols):
                        cell = sh.cell(r, c)
                        if cell.ctype == xlrd.XL_CELL_DATE:
                            row.append(xlrd.xldate.xldate_as_datetime(cell.value, book.datemode))
                        else:
                            row.append(cell.value if cell.value != "" else None)
                    rows.append(row)
                out.append((sh.name, rows))
            return out
        # CSV
        raw = path.read_bytes()
        for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
            try:
                text = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        try:
            dialect = csv.Sniffer().sniff(text[:20000], delimiters=",;\t|")
        except csv.Error:
            dialect = csv.excel
        rows = [r for _, r in zip(range(max_rows), csv.reader(io.StringIO(text), dialect))]
        return [(path.stem, [[c if c != "" else None for c in r] for r in rows])]
    except CorruptFile:
        raise
    except Exception as e:  # noqa: BLE001 - library errors vary by format
        raise CorruptFile(f"The spreadsheet is damaged or not a valid {ext[1:].upper()} file ({type(e).__name__}: {e}).") from e


def _norm_header(h) -> str:
    return re.sub(r"[^a-z0-9#]+", " ", str(h or "").lower()).strip()


def map_headers(row: list) -> dict[str, int]:
    """Map our field names to column positions, by fuzzy matching the header text."""
    mapping: dict[str, tuple[int, float]] = {}
    for col, h in enumerate(row):
        h = _norm_header(h)
        if not h or len(h) > 40:
            continue
        match = process.extractOne(h, [a for a, _ in _CHOICES], scorer=fuzz.ratio, score_cutoff=86)
        if not match:
            continue
        key = _CHOICES[match[2]][1]
        if key not in mapping or match[1] > mapping[key][1]:
            mapping[key] = (col, match[1])
    out = {k: v[0] for k, v in mapping.items()}
    # "amount" is a line amount only when the sheet has line-item columns; otherwise it is the invoice total.
    if "line_amount" in out and "description" not in out and "quantity" not in out and "total" not in out:
        out["total"] = out.pop("line_amount")
    return out


def _find_header(rows: list[list]) -> tuple[int, dict[str, int]] | None:
    for i, row in enumerate(rows[:15]):
        m = map_headers(row)
        if "invoice_number" in m and len(m) >= 3:
            return i, m
    return None


def _sheet_text(name: str, rows: list[list]) -> list[str]:
    """Searchable text for a sheet, in chunks of ROWS_PER_PAGE rows."""
    lines = ["   ".join(_cell_text(c) for c in row if c not in (None, "")) for row in rows]
    lines = [ln for ln in lines if ln]
    chunks = [lines[i:i + ROWS_PER_PAGE] for i in range(0, len(lines), ROWS_PER_PAGE)] or [[]]
    return [f"Sheet: {name}\n" + "\n".join(c) for c in chunks]


def _value(field: str, raw):
    if raw in (None, ""):
        return None
    if field in ("subtotal", "tax", "total", "quantity", "unit_price", "line_amount"):
        return parse_amount(raw)
    if field == "invoice_date":
        return parse_date(raw)
    if field == "currency":
        s = str(raw).strip().upper()
        return s if s in CURRENCY_CODES else detect_currency(str(raw))[0]
    return str(raw).strip() if not isinstance(raw, float) else _cell_text(raw)


def _table_invoices(name: str, rows: list[list], header_at: int, cols: dict[str, int]) -> list[dict]:
    groups: dict[str, dict] = {}
    order: list[str] = []
    for r_idx in range(header_at + 1, len(rows)):
        row = rows[r_idx]
        def get(key):
            c = cols.get(key)
            return row[c] if c is not None and c < len(row) else None
        num = get("invoice_number")
        if num in (None, ""):
            continue
        num = _cell_text(num)
        key = num.upper()
        g = groups.get(key)
        if g is None:
            g = groups[key] = {"rows": [], "number": num}
            order.append(key)
        g["rows"].append((r_idx, row, get))
    out = []
    for key in order:
        g = groups[key]
        ex = Extraction(extractor="table")
        first_row = g["rows"][0][0] + 1
        last_row = g["rows"][-1][0] + 1
        for field in ("invoice_number", "invoice_date", "supplier_name", "customer_name", "subtotal", "tax", "total", "currency"):
            for r_idx, row, get in g["rows"]:
                raw = get(field)
                val = _value(field, raw)
                if field == "invoice_date" and val is not None:
                    val, ambiguous = val
                    if val is None:
                        continue
                    ex.fields[field] = FieldValue(val, 0.75 if ambiguous else 0.97,
                                                  f"sheet '{name}' row {r_idx + 1}: {_cell_text(raw)}", "table",
                                                  "day/month order is ambiguous" if ambiguous else None)
                    break
                if val is not None:
                    ex.fields[field] = FieldValue(val, 0.97, f"sheet '{name}' row {r_idx + 1}: {_cell_text(raw)}", "table")
                    break
        if ("description" in cols or "quantity" in cols) and ("line_amount" in cols or "unit_price" in cols):
            for r_idx, row, get in g["rows"]:
                desc = get("description")
                li = LineItem(description=_cell_text(desc) or None, quantity=_value("quantity", get("quantity")),
                              unit_price=_value("unit_price", get("unit_price")),
                              amount=_value("line_amount", get("line_amount")),
                              evidence=f"sheet '{name}' row {r_idx + 1}")
                if li.description or li.amount is not None:
                    ex.line_items.append(li)
        text = "\n".join(" | ".join(_cell_text(c) for c in row if c not in (None, "")) for _, row, _ in g["rows"])
        out.append({"extraction": ex, "sheet_name": name, "row_from": first_row, "row_to": last_row, "text": text})
    return out


def read_spreadsheet(path: Path, kind: str, max_rows: int) -> SheetResult:
    sheets = _read_rows(path, kind, max_rows)
    res = SheetResult()
    if not sheets or all(not any(any(c not in (None, "") for c in r) for r in rows) for _, rows in sheets):
        raise CorruptFile("The spreadsheet is empty.")
    page_no = 0
    for name, rows in sheets:
        rows = [r for r in rows if any(c not in (None, "") for c in r)]
        if not rows:
            continue
        if len(rows) >= max_rows:
            res.notes.append(f"sheet '{name}' has more than {max_rows:,} rows; only the first {max_rows:,} were read")
        first_page = page_no + 1
        for chunk in _sheet_text(name, rows):
            page_no += 1
            res.pages.append(Page(page_no, chunk, method="sheet", sheet_name=name))
        found = _find_header(rows)
        if found:
            res.table_invoices.extend(_table_invoices(name, rows, *found))
        else:
            res.text_sheets.append({"sheet_name": name, "page_from": first_page, "page_to": page_no,
                                    "text": "\n".join(p.text for p in res.pages[first_page - 1:])})
    res.table_invoices = _merge_sheets(res.table_invoices)
    return res


def _merge_sheets(found: list[dict]) -> list[dict]:
    """A header sheet and a line-items sheet describe the same invoices: join them by invoice number."""
    merged: dict[str, dict] = {}
    order = []
    for t in found:
        key = (normalize_invoice_number(t["extraction"].get("invoice_number")) or "")
        if key not in merged:
            merged[key] = t
            order.append(key)
            continue
        base, ex = merged[key], t["extraction"]
        for name, fv in ex.fields.items():
            if base["extraction"].fields[name].value is None and fv.value is not None:
                base["extraction"].fields[name] = fv
        if ex.line_items and not base["extraction"].line_items:
            base["extraction"].line_items = ex.line_items
        if t["sheet_name"] not in base["sheet_name"].split(" + "):
            base["sheet_name"] = f"{base['sheet_name']} + {t['sheet_name']}"
        base["text"] += "\n" + t["text"]
    return [merged[k] for k in order]
