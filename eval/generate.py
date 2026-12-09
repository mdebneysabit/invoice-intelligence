"""Generate the labelled evaluation set: invoices with known correct answers.

Run:  .venv/bin/python eval/generate.py [--seed 7] [--stress-pages 1000]

Writes eval/data/ (files) and eval/data/labels.json (the correct answers).
Every invoice is generated from random but valid data, then rendered in one of
five layouts, and saved as a digital PDF, a degraded scan, a phone-style photo
or a TIFF. Spreadsheet registers list the same invoices (some with deliberate
differences) so PDF-to-Excel cross-checks can be measured. Some invoices carry
seeded errors (wrong totals, line items that don't add up, missing fields) so
the validation rules can be measured too.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import random
import shutil
import subprocess
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "data"
TODAY = date(2026, 12, 9)

SUPPLIERS = ["Brightwave Technologies Ltd", "Northwind Traders", "Meghna Packaging Ltd", "Contoso Cloud Services",
             "Padma Textiles Ltd", "Apex Office Supplies", "Bluefin Logistics GmbH", "Sundarban Agro Foods",
             "Kestrel Consulting LLP", "Orion Print House", "Delta Electrical Works", "Greenleaf Catering",
             "Vertex Software Inc", "Riverstone Hardware", "Lumen Media Pvt Ltd", "Harbor Freight Partners"]
CUSTOMERS = ["Globex Corporation", "Daffodil Retail Ltd", "Initech Systems", "Umbrella Health Care",
             "Rangpur Foundry Ltd", "Stark Industries", "Wayne Enterprises", "Acme Corporation",
             "Jamuna Builders", "Cyberdyne Analytics", "Hooli Bangladesh", "Wonka Confectionery"]
CATALOG = [("Cloud hosting - standard plan", 120, 2400), ("Annual software licence", 300, 5000),
           ("Support hours", 25, 120), ("A4 paper, 500 sheets", 4, 9), ("Toner cartridge", 35, 95),
           ("Freight charges", 60, 900), ("Consulting - system audit", 400, 3000), ("Office chairs", 80, 350),
           ("Packaging cartons", 1, 3), ("LED panel light", 12, 45), ("Catering - staff lunch", 6, 15),
           ("Network switch 24-port", 150, 600), ("Printing - brochures", 1, 2), ("Data migration service", 500, 4000),
           ("Laptop repair", 40, 220), ("Courier delivery", 5, 40)]
CURRENCIES = {"USD": "$", "EUR": "€", "GBP": "£", "BDT": "BDT ", "INR": "INR "}
TAX_RATES = [Decimal("0"), Decimal("5"), Decimal("7.5"), Decimal("10"), Decimal("15"), Decimal("20")]
CENT = Decimal("0.01")


@dataclass
class Line:
    description: str
    quantity: Decimal
    unit_price: Decimal
    amount: Decimal


@dataclass
class Invoice:
    invoice_number: str
    invoice_date: date
    supplier_name: str
    customer_name: str | None
    currency: str
    lines: list[Line]
    tax_rate: Decimal
    subtotal: Decimal
    tax: Decimal | None
    total: Decimal
    printed_total: Decimal          # what the document says (differs when a wrong total is seeded)
    expected_issues: list[str] = field(default_factory=list)
    show_currency: bool = True

    def label(self) -> dict:
        """The correct answer: what is written on the document."""
        return {
            "invoice_number": self.invoice_number,
            "invoice_date": self.invoice_date.isoformat(),
            "supplier_name": self.supplier_name,
            "customer_name": self.customer_name,
            "subtotal": str(self.subtotal),
            "tax": str(self.tax) if self.tax is not None else None,
            "total": str(self.printed_total),
            "currency": self.currency if self.show_currency else None,
            "line_items": [{"description": li.description, "quantity": str(li.quantity),
                            "unit_price": str(li.unit_price), "amount": str(li.amount)} for li in self.lines],
            "expected_issues": sorted(set(self.expected_issues)),
        }


def money(v: Decimal, style: str) -> str:
    """Format an amount the way the layout prints it."""
    q = v.quantize(CENT, ROUND_HALF_UP)
    neg = q < 0
    q = abs(q)
    whole, frac = f"{q:.2f}".split(".")
    if style == "eu":
        s = f"{int(whole):,}".replace(",", ".") + "," + frac
    elif style == "in":                                   # Indian grouping: 12,34,567.00
        w = whole
        if len(w) > 3:
            head, tail = w[:-3], w[-3:]
            groups = []
            while len(head) > 2:
                groups.insert(0, head[-2:])
                head = head[:-2]
            if head:
                groups.insert(0, head)
            w = ",".join(groups + [tail])
        s = f"{w}.{frac}"
    else:
        s = f"{int(whole):,}.{frac}"
    return f"-{s}" if neg else s


def new_invoice(rng: random.Random, idx: int, currency: str | None = None) -> Invoice:
    currency = currency or rng.choice(list(CURRENCIES))
    scale = Decimal(rng.choice([1, 1, 1, 85, 110])) if currency in ("BDT", "INR") else Decimal(1)
    lines = []
    for desc, lo, hi in rng.sample(CATALOG, rng.randint(1, 7)):
        qty = Decimal(rng.choice([1, 1, 2, 3, 5, 10, 12, 20, 50]))
        unit = (Decimal(rng.randint(lo * 100, hi * 100)) / 100 * scale).quantize(CENT)
        lines.append(Line(desc, qty, unit, (qty * unit).quantize(CENT)))
    subtotal = sum((li.amount for li in lines), Decimal("0"))
    rate = rng.choice(TAX_RATES)
    tax = (subtotal * rate / 100).quantize(CENT, ROUND_HALF_UP) if rate else None
    total = subtotal + (tax or 0)
    year = 2026
    fmt = rng.choice(["INV-{y}-{n:04d}", "{p}/{y2}/{n:04d}", "{n:06d}", "INV{n:05d}", "{p}-{n:05d}"])
    prefix = "".join(w[0] for w in rng.choice(SUPPLIERS).split()[:2]).upper()
    number = fmt.format(y=year, y2=year % 100, n=1000 + idx * 7 + rng.randint(0, 6), p=prefix)
    d = TODAY - timedelta(days=rng.randint(3, 300))
    return Invoice(number, d, rng.choice(SUPPLIERS), rng.choice(CUSTOMERS), currency, lines, rate,
                   subtotal, tax, total, total)


def seed_errors(inv: Invoice, rng: random.Random, kind: str) -> None:
    if kind == "wrong_total":
        inv.printed_total = inv.total + Decimal(rng.choice([10, 100, 1000])) + Decimal("0.50")
        inv.expected_issues.append("total_mismatch")
    elif kind == "lines_dont_add_up":
        inv.lines[0].amount += Decimal(rng.choice([5, 50, 500]))
        inv.expected_issues += ["line_items_mismatch", "line_amount_mismatch"]
    elif kind == "no_customer":
        inv.customer_name = None
        inv.expected_issues.append("missing_field")
    elif kind == "no_currency":
        inv.show_currency = False
        inv.expected_issues.append("missing_field")
    if inv.tax is None:
        inv.expected_issues.append("missing_field")          # no tax line printed


# ---------------- PDF layouts ----------------

def _draw_table(c, inv, style, sym, x, y, rows, w=500, start_no=0):
    c.setFont("Helvetica-Bold", 9)
    c.drawString(x, y, "Description")
    c.drawRightString(x + w - 190, y, "Qty")
    c.drawRightString(x + w - 95, y, "Unit Price")
    c.drawRightString(x + w, y, "Amount")
    c.line(x, y - 4, x + w, y - 4)
    c.setFont("Helvetica", 9)
    for li in rows:
        y -= 16
        c.drawString(x, y, li.description)
        c.drawRightString(x + w - 190, y, f"{li.quantity:g}")
        c.drawRightString(x + w - 95, y, money(li.unit_price, style))
        c.drawRightString(x + w, y, money(li.amount, style))
    return y


def _totals(c, inv, style, labels, x, y, cur_txt):
    c.setFont("Helvetica", 10)
    y -= 22
    c.drawString(x, y, labels[0])
    c.drawRightString(x + 230, y, money(inv.subtotal, style))
    if inv.tax is not None:
        y -= 16
        c.drawString(x, y, labels[1].format(rate=f"{inv.tax_rate:g}"))
        c.drawRightString(x + 230, y, money(inv.tax, style))
    y -= 18
    c.setFont("Helvetica-Bold", 11)
    c.drawString(x, y, labels[2])
    c.drawRightString(x + 230, y, f"{cur_txt}{money(inv.printed_total, style)}")
    return y


def render_pdf(inv: Invoice, layout: str, path: Path | None = None, c=None) -> None:
    own = c is None
    if own:
        c = canvas.Canvas(str(path), pagesize=A4)
    W, H = A4
    style = {"eu": "eu", "bd": "in"}.get(layout, "en")
    if inv.currency in ("BDT", "INR") and layout != "eu":
        style = "in"
    if layout == "eu" and inv.currency not in ("EUR", "GBP"):
        style = "en"
    sym = CURRENCIES[inv.currency] if inv.show_currency else ""
    if layout == "bd" and inv.show_currency:
        sym = f"{inv.currency} "
    date_txt = {"classic": inv.invoice_date.strftime("%d/%m/%Y"), "modern": inv.invoice_date.strftime("%b %d, %Y"),
                "eu": inv.invoice_date.strftime("%d.%m.%Y"), "bd": inv.invoice_date.strftime("%d-%b-%Y"),
                "receipt": inv.invoice_date.isoformat()}[layout]
    pages = [inv.lines[i:i + 5] for i in range(0, len(inv.lines), 5)] if len(inv.lines) > 5 and layout == "classic" else [inv.lines]
    for pno, rows in enumerate(pages, start=1):
        y = H - 60
        if layout == "classic":
            c.setFont("Helvetica-Bold", 16); c.drawString(50, y, inv.supplier_name.upper())
            c.setFont("Helvetica", 9); c.drawString(50, y - 14, "House 12, Road 5, Dhanmondi, Dhaka 1205")
            c.setFont("Helvetica-Bold", 20); c.drawRightString(W - 50, y, "INVOICE")
            c.setFont("Helvetica", 10)
            c.drawRightString(W - 50, y - 24, f"Invoice No: {inv.invoice_number}")
            c.drawRightString(W - 50, y - 38, f"Date: {date_txt}")
            c.drawRightString(W - 50, y - 52, f"Due Date: {(inv.invoice_date + timedelta(days=30)).strftime('%d/%m/%Y')}")
            if len(pages) > 1:
                c.drawRightString(W - 50, y - 66, f"Page {pno} of {len(pages)}")
            if inv.customer_name:
                c.setFont("Helvetica-Bold", 10); c.drawString(50, y - 80, "Bill To:")
                c.setFont("Helvetica", 10); c.drawString(50, y - 94, inv.customer_name)
            y = _draw_table(c, inv, style, sym, 50, y - 130, rows)
            if pno == len(pages):
                _totals(c, inv, style, ("Subtotal", "VAT ({rate}%)", "Total Due"), 320, y, sym)
        elif layout == "modern":
            c.setFont("Helvetica-Bold", 22); c.drawString(50, y, "TAX INVOICE")
            c.setFont("Helvetica", 10)
            c.drawString(50, y - 30, f"From: {inv.supplier_name}")
            c.drawString(50, y - 44, f"Invoice #: {inv.invoice_number}")
            c.drawString(50, y - 58, f"Issue Date: {date_txt}")
            if inv.customer_name:
                c.drawString(320, y - 30, f"Billed To: {inv.customer_name}")
            c.drawString(320, y - 44, "Payment terms: Net 15")
            y = _draw_table(c, inv, style, sym, 50, y - 100, rows)
            _totals(c, inv, style, ("Sub-total", "Sales Tax {rate}%", "Grand Total"), 320, y, sym)
        elif layout == "eu":
            c.setFont("Helvetica-Bold", 14); c.drawString(50, y, inv.supplier_name)
            c.setFont("Helvetica", 9); c.drawString(50, y - 13, "Industriestrasse 4, 20095 Hamburg - VAT No: DE811907980")
            c.setFont("Helvetica", 10)
            c.drawString(50, y - 50, f"Invoice number: {inv.invoice_number}")
            c.drawString(50, y - 64, f"Date of issue: {date_txt}")
            if inv.customer_name:
                c.drawString(50, y - 86, f"Customer: {inv.customer_name}")
            y = _draw_table(c, inv, style, sym, 50, y - 120, rows)
            cur = f"{inv.currency} " if inv.show_currency else ""
            _totals(c, inv, style, ("Net amount", "VAT {rate}%", "Total amount"), 320, y, cur)
        elif layout == "bd":
            c.setFont("Helvetica-Bold", 13); c.drawCentredString(W / 2, y, "BILL / INVOICE")
            c.setFont("Helvetica", 10)
            c.drawString(50, y - 30, f"Seller: {inv.supplier_name}")
            c.drawString(50, y - 44, f"Bill No. {inv.invoice_number}")
            c.drawString(330, y - 44, f"Dated: {date_txt}")
            if inv.customer_name:
                c.drawString(50, y - 58, f"Buyer: {inv.customer_name}")
            c.drawString(50, y - 72, "BIN: 000123456-0101")
            y = _draw_table(c, inv, style, sym, 50, y - 110, rows)
            cur = f" ({inv.currency})" if inv.show_currency else ""
            _totals(c, inv, style, ("Total before VAT", "VAT @ {rate}%", f"Total Payable{cur}"), 320, y, "")
        else:  # receipt
            c.setFont("Helvetica-Bold", 14); c.drawString(50, y, inv.supplier_name)
            c.setFont("Helvetica", 10)
            c.drawString(50, y - 24, f"Receipt No: {inv.invoice_number}")
            c.drawString(50, y - 38, f"Date: {date_txt}")
            if inv.customer_name:
                c.drawString(50, y - 52, f"Sold To: {inv.customer_name}")
            y = _draw_table(c, inv, style, sym, 50, y - 90, rows, w=420)
            _totals(c, inv, style, ("Subtotal", "Tax {rate}%", "Amount Due"), 240, y, sym)
        c.showPage()
    if own:
        c.save()


# ---------------- scans and photos ----------------

def pdf_to_images(pdf: Path, dpi: int) -> list[Image.Image]:
    import pypdfium2 as pdfium
    doc = pdfium.PdfDocument(str(pdf))
    imgs = [doc[i].render(scale=dpi / 72, grayscale=True).to_pil() for i in range(len(doc))]
    doc.close()
    return imgs


def degrade(img: Image.Image, rng: random.Random, level: str) -> Image.Image:
    img = img.convert("L")
    if level == "photo":
        img = img.resize((int(img.width * 0.75), int(img.height * 0.75)))
        arr = np.asarray(img).astype(np.float32)
        grad = np.linspace(rng.uniform(0.65, 0.8), 1.0, arr.shape[1])[None, :]      # uneven light
        arr = arr * grad + rng.uniform(5, 25)
        img = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))
    angle = rng.uniform(-2.5, 2.5) if level == "photo" else rng.uniform(-1.2, 1.2)
    img = img.rotate(angle, expand=True, fillcolor=235)
    img = img.filter(ImageFilter.GaussianBlur(rng.uniform(0.4, 1.0)))
    arr = np.asarray(img).astype(np.float32)
    arr += np.random.default_rng(rng.randint(0, 10**6)).normal(0, rng.uniform(6, 14), arr.shape)
    arr = 255 - (255 - arr) * rng.uniform(0.75, 0.95)                                # faded ink
    img = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=rng.randint(40, 70))                                # compression artefacts
    return Image.open(io.BytesIO(buf.getvalue())).convert("L")


# ---------------- spreadsheets ----------------

def register_rows(invs: list[Invoice]) -> tuple[list[list], list[list]]:
    head = ["Invoice No", "Invoice Date", "Supplier", "Customer", "Currency", "Subtotal", "VAT", "Total"]
    rows = [head] + [[i.invoice_number, i.invoice_date, i.supplier_name, i.customer_name or "", i.currency,
                      float(i.subtotal), float(i.tax) if i.tax is not None else None, float(i.printed_total)] for i in invs]
    lhead = ["Invoice No", "Description", "Qty", "Unit Price", "Line Total"]
    lrows = [lhead] + [[i.invoice_number, li.description, float(li.quantity), float(li.unit_price), float(li.amount)]
                       for i in invs for li in i.lines]
    return rows, lrows


def write_xlsx(path: Path, sheets: dict[str, list[list]]) -> None:
    import openpyxl
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for name, rows in sheets.items():
        ws = wb.create_sheet(name)
        for r in rows:
            ws.append(r)
        for cell in ws["B"][1:]:
            if isinstance(cell.value, date):
                cell.number_format = "DD/MM/YYYY"
    wb.save(path)


def expect_cross_checks(labels: list[dict]) -> None:
    """Invoices that share a number are, by construction, the same invoice in two files.
    Identical copies of the same kind are duplicates; any differing value is a mismatch."""
    by_num: dict[str, list[tuple[dict, dict]]] = {}
    for f in labels:
        for lab in f["invoices"]:
            by_num.setdefault(lab["invoice_number"], []).append((f, lab))
    keys = ("invoice_date", "subtotal", "tax", "total", "currency", "customer_name")
    for entries in by_num.values():
        for i, (fa, a) in enumerate(entries):
            for fb, b in entries[:i] + entries[i + 1:]:
                if fa is fb:
                    continue
                differs = any(a[k] is not None and b[k] is not None and a[k] != b[k] for k in keys)
                kind_a = "sheet" if fa["kind"] in ("spreadsheet", "csv") else "doc"
                kind_b = "sheet" if fb["kind"] in ("spreadsheet", "csv") else "doc"
                if differs:
                    a["expected_issues"].append("cross_check_mismatch")
                elif kind_a == kind_b:
                    a["expected_issues"].append("duplicate_invoice")
            a["expected_issues"] = sorted(set(a["expected_issues"]))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--stress-pages", type=int, default=1000)
    ap.add_argument("--out", type=Path, default=ROOT / "data", help="output folder (it is replaced)")
    args = ap.parse_args()
    global OUT
    OUT = args.out.resolve()
    rng = random.Random(args.seed)
    if OUT.exists():
        shutil.rmtree(OUT)
    for sub in ("pdf", "scan", "photo", "multi", "sheets", "broken", "stress"):
        (OUT / sub).mkdir(parents=True)
    labels: list[dict] = []
    layouts = ["classic", "modern", "eu", "bd", "receipt"]
    errors = ["wrong_total", "lines_dont_add_up", "no_customer", "no_currency"]
    idx = 0

    def make(layout: str) -> Invoice:
        nonlocal idx
        idx += 1
        cur = {"eu": rng.choice(["EUR", "EUR", "GBP"]), "bd": rng.choice(["BDT", "BDT", "INR"])}.get(layout)
        inv = new_invoice(rng, idx, cur)
        if rng.random() < 0.3:
            seed_errors(inv, rng, rng.choice(errors))
        elif inv.tax is None:
            inv.expected_issues.append("missing_field")
        return inv

    def add(rel: str, kind: str, variant: str, layout: str | None, invs: list[Invoice], expect: str = "ok", note: str = ""):
        labels.append({"file": rel, "kind": kind, "variant": variant, "layout": layout, "expect": expect,
                       "note": note, "invoices": [i.label() for i in invs]})

    all_invoices: list[Invoice] = []
    # 1) digital PDFs: 4 per layout
    for layout in layouts:
        for _ in range(4):
            inv = make(layout); all_invoices.append(inv)
            rel = f"pdf/{inv.invoice_number.replace('/', '-')}.pdf"
            render_pdf(inv, layout, OUT / rel)
            add(rel, "pdf", "digital", layout, [inv])
    # 2) scanned PDFs (image-only): 3 per layout
    for layout in layouts:
        for _ in range(3):
            inv = make(layout); all_invoices.append(inv)
            tmp = OUT / "scan" / "_tmp.pdf"
            render_pdf(inv, layout, tmp)
            imgs = [degrade(im, rng, "scan") for im in pdf_to_images(tmp, 200)]
            tmp.unlink()
            rel = f"scan/{inv.invoice_number.replace('/', '-')}_scan.pdf"
            imgs[0].save(OUT / rel, "PDF", resolution=200, save_all=True, append_images=imgs[1:])
            add(rel, "pdf", "scan", layout, [inv])
    # 3) photos: PNG, JPG and TIFF, 3 per layout
    for layout in layouts:
        for ext in ("png", "jpg", "tiff"):
            inv = make(layout)
            while ext != "tiff" and layout == "classic" and len(inv.lines) > 5:
                idx -= 1
                inv = make(layout)
            all_invoices.append(inv)
            tmp = OUT / "photo" / "_tmp.pdf"
            render_pdf(inv, layout, tmp)
            imgs = [degrade(im, rng, "photo") for im in pdf_to_images(tmp, 220)]
            tmp.unlink()
            rel = f"photo/{inv.invoice_number.replace('/', '-')}_photo.{ext}"
            if ext == "tiff":
                imgs[0].save(OUT / rel, "TIFF", save_all=True, append_images=imgs[1:], compression="tiff_lzw")
            elif ext == "png":
                imgs[0].save(OUT / rel)
            else:
                imgs[0].save(OUT / rel, quality=75)
            add(rel, "image", "photo", layout, [inv], note=f"{len(imgs)} page(s)")
    # 4) one PDF holding 25 invoices (some multi-page), all classic or modern
    multi = []
    c = canvas.Canvas(str(OUT / "multi" / "batch_25_invoices.pdf"), pagesize=A4)
    for i in range(25):
        layout = rng.choice(["classic", "modern", "eu", "bd"])
        inv = make(layout); multi.append(inv)
        render_pdf(inv, layout, c=c)
    c.save()
    add("multi/batch_25_invoices.pdf", "pdf", "multi", "mixed", multi)
    # 5) duplicate: the same invoice uploaded again as a scan
    dup = all_invoices[0]
    tmp = OUT / "scan" / "_tmp.pdf"
    render_pdf(dup, "classic", tmp)
    imgs = [degrade(im, rng, "scan") for im in pdf_to_images(tmp, 200)]
    tmp.unlink()
    rel = f"scan/{dup.invoice_number.replace('/', '-')}_copy_scan.pdf"
    imgs[0].save(OUT / rel, "PDF", resolution=200, save_all=True, append_images=imgs[1:])
    labels.append({"file": rel, "kind": "pdf", "variant": "scan", "layout": "classic", "expect": "ok",
                   "note": "second copy of an invoice already in pdf/", "invoices": [dup.label()]})
    # 6) spreadsheet registers listing the PDF invoices, with 3 deliberate differences
    reg = [Invoice(**{**asdict(i), "lines": [Line(**asdict(li)) for li in i.lines],
                      "expected_issues": [e for e in i.expected_issues if e == "missing_field"]})
           for i in all_invoices[:20]]
    for i in reg:
        i.show_currency = True
        i.printed_total = i.total
        i.lines = [Line(li.description, li.quantity, li.unit_price, (li.quantity * li.unit_price).quantize(CENT)) for li in i.lines]
        i.expected_issues = ["missing_field"] if i.customer_name is None or i.tax is None else []
    for i in reg[2:5]:
        i.printed_total = i.total + Decimal("250.00")
        i.subtotal = i.subtotal + Decimal("250.00")
    rows, lrows = register_rows(reg)
    write_xlsx(OUT / "sheets" / "register_q3.xlsx", {"Invoices": rows, "Lines": lrows})
    add("sheets/register_q3.xlsx", "spreadsheet", "register", None, reg, note="lists the first 20 PDF invoices")
    reg2 = [new_invoice(rng, 900 + k) for k in range(15)]
    rows2, _ = register_rows(reg2)
    with open(OUT / "sheets" / "payables_export.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        for r in rows2:
            w.writerow([x.strftime("%d/%m/%Y") if isinstance(x, date) else ("" if x is None else x) for x in r])
    for i in reg2:
        i.expected_issues = ["missing_field"] if i.tax is None else []
    add("sheets/payables_export.csv", "csv", "register", None, reg2)
    for lab in labels[-1]["invoices"]:
        lab["line_items"] = []          # the CSV export has no line-item columns
    reg3 = [new_invoice(rng, 950 + k) for k in range(10)]
    rows3, lrows3 = register_rows(reg3)
    write_xlsx(OUT / "sheets" / "_tmp_xls.xlsx", {"Invoices": rows3, "Lines": lrows3})
    soffice = shutil.which("soffice") or "/Applications/LibreOffice.app/Contents/MacOS/soffice"
    subprocess.run([soffice, "--headless", "--convert-to", "xls", "--outdir", str(OUT / "sheets"),
                    str(OUT / "sheets" / "_tmp_xls.xlsx")], check=True, capture_output=True)
    (OUT / "sheets" / "_tmp_xls.xlsx").unlink()
    (OUT / "sheets" / "_tmp_xls.xls").rename(OUT / "sheets" / "legacy_register.xls")
    for i in reg3:
        i.expected_issues = ["missing_field"] if i.tax is None else []
    add("sheets/legacy_register.xls", "spreadsheet", "register", None, reg3)
    # an invoice typed into Excel as a form (no table header)
    form_inv = new_invoice(rng, 990, "USD")
    form = [["ACME Invoice Form"], ["Invoice No", form_inv.invoice_number], ["Invoice Date", form_inv.invoice_date],
            ["Supplier", form_inv.supplier_name], ["Bill To", form_inv.customer_name], [],
            ["Description", "Qty", "Unit Price", "Amount"]] + \
           [[li.description, float(li.quantity), float(li.unit_price), float(li.amount)] for li in form_inv.lines] + \
           [[], ["Subtotal", "", "", float(form_inv.subtotal)]] + \
           ([["Tax", "", "", float(form_inv.tax)]] if form_inv.tax is not None else []) + \
           [["Total (USD)", "", "", float(form_inv.total)]]
    write_xlsx(OUT / "sheets" / "invoice_form.xlsx", {"Invoice": form, "Notes": [["Approved by finance"], ["Paid by bank transfer"]]})
    form_inv.expected_issues = ["missing_field"] if form_inv.tax is None else []
    add("sheets/invoice_form.xlsx", "spreadsheet", "form", None, [form_inv])
    # 7) broken files: should fail cleanly, not crash
    good = (OUT / labels[0]["file"]).read_bytes()
    (OUT / "broken" / "truncated.pdf").write_bytes(good[: len(good) // 3])
    (OUT / "broken" / "random_bytes.png").write_bytes(bytes(rng.getrandbits(8) for _ in range(4000)))
    (OUT / "broken" / "empty.csv").write_bytes(b"")
    (OUT / "broken" / "text_named.xlsx").write_text("this is not a spreadsheet\n")
    from pypdf import PdfReader, PdfWriter
    wr = PdfWriter(clone_from=PdfReader(OUT / labels[0]["file"]))
    wr.encrypt("secret")
    wr.write(OUT / "broken" / "password.pdf")
    head = (OUT / labels[20]["file"]).read_bytes()[:2]
    jpg = next(p for p in (OUT / "photo").glob("*.jpg")).read_bytes()
    (OUT / "broken" / "cut_off_photo.jpg").write_bytes(jpg[: len(jpg) // 4])
    for name in ("truncated.pdf", "random_bytes.png", "empty.csv", "text_named.xlsx", "password.pdf", "cut_off_photo.jpg"):
        labels.append({"file": f"broken/{name}", "kind": "broken", "variant": "broken", "layout": None,
                       "expect": "fail", "note": "", "invoices": []})
    del head
    # 8) stress test: one long digital PDF (timing only, labelled too)
    if args.stress_pages:
        stress = []
        c = canvas.Canvas(str(OUT / "stress" / f"stress_{args.stress_pages}_pages.pdf"), pagesize=A4)
        while sum(1 if len(i.lines) <= 5 else 2 for i in stress) < args.stress_pages:
            inv = new_invoice(rng, 2000 + len(stress))
            if len(inv.lines) > 5 and sum(1 if len(i.lines) <= 5 else 2 for i in stress) + 2 > args.stress_pages:
                inv.lines = inv.lines[:5]
                inv.subtotal = sum((li.amount for li in inv.lines), Decimal("0"))
                inv.tax = (inv.subtotal * inv.tax_rate / 100).quantize(CENT, ROUND_HALF_UP) if inv.tax_rate else None
                inv.total = inv.printed_total = inv.subtotal + (inv.tax or 0)
            inv.invoice_number = f"ST-{len(stress) + 1:05d}"
            stress.append(inv)
            render_pdf(inv, "classic", c=c)
        c.save()
        for i in stress:
            if i.tax is None:
                i.expected_issues.append("missing_field")
        add(f"stress/stress_{args.stress_pages}_pages.pdf", "pdf", "stress", "classic", stress)
    expect_cross_checks(labels)
    (OUT / "labels.json").write_text(json.dumps({"seed": args.seed, "generated_for": TODAY.isoformat(),
                                                 "files": labels}, indent=1))
    n_inv = sum(len(f["invoices"]) for f in labels)
    print(f"{len(labels)} files, {n_inv} labelled invoices -> {OUT}")


if __name__ == "__main__":
    main()
