"""Builds the sample files the tests use: digital and scanned PDFs, photos, spreadsheets, broken files."""
from __future__ import annotations

import csv
import io
import random
from pathlib import Path

import openpyxl
from PIL import Image, ImageFilter
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

INVOICE_A = {
    "number": "INV-2026-0042", "date": "2026-03-14", "supplier": "Apex Office Supplies Ltd",
    "customer": "Northwind Traders", "currency": "USD",
    "lines": [("Toner cartridge", 4, "45.00", "180.00"), ("A4 paper, 500 sheets", 10, "6.50", "65.00"),
              ("Laptop repair", 1, "120.00", "120.00")],
    "subtotal": "365.00", "tax": "36.50", "total": "401.50",
}
INVOICE_B = {
    "number": "BL-7781", "date": "2026-05-02", "supplier": "Riverstone Hardware",
    "customer": "Contoso Ltd", "currency": "EUR",
    "lines": [("Network switch 24-port", 2, "310.00", "620.00"), ("Courier delivery", 1, "25.00", "25.00")],
    "subtotal": "645.00", "tax": "122.55", "total": "767.55",
}


def invoice_lines(inv: dict, total: str | None = None) -> list[str]:
    out = [inv["supplier"], "12 Market Road, Springfield", "", "INVOICE", "",
           f"Invoice No: {inv['number']}", f"Invoice Date: {inv['date']}", f"Bill To: {inv['customer']}", "",
           "Description            Qty     Unit Price      Amount"]
    for d, q, u, a in inv["lines"]:
        out.append(f"{d:<22} {q:>3}   {u:>12}   {a:>9}")
    out += ["", f"Subtotal: {inv['subtotal']}", f"VAT 10%: {inv['tax']}",
            f"Total Due: {inv['currency']} {total or inv['total']}", "", "Thank you for your business."]
    return out


def write_pdf(path: Path, pages: list[list[str]]) -> Path:
    c = canvas.Canvas(str(path), pagesize=A4)
    for lines in pages:
        y = 800
        for line in lines:
            c.setFont("Courier", 10)
            c.drawString(50, y, line)
            y -= 15
        c.showPage()
    c.save()
    return path


def render(lines: list[str], scale: float = 3.0) -> Image.Image:
    """Draws the invoice through reportlab + pdfium so the text looks like a real page."""
    import pypdfium2 as pdfium
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    y = 800
    for line in lines:
        c.setFont("Courier", 10)
        c.drawString(50, y, line)
        y -= 15
    c.showPage(); c.save()
    pdf = pdfium.PdfDocument(buf.getvalue())
    img = pdf[0].render(scale=scale).to_pil().convert("L")
    pdf.close()
    return img


def scanned(img: Image.Image, angle: float = 1.2, noise: int = 12, seed: int = 3) -> Image.Image:
    rnd = random.Random(seed)
    img = img.rotate(angle, expand=True, fillcolor=255, resample=Image.BICUBIC)
    px = img.load()
    w, h = img.size
    for _ in range(w * h // 400):
        x, y = rnd.randrange(w), rnd.randrange(h)
        px[x, y] = max(0, min(255, px[x, y] + rnd.randint(-noise * 8, noise * 8)))
    return img.filter(ImageFilter.GaussianBlur(0.6))


def write_xlsx(path: Path, rows: list[list], sheet: str = "Invoices", extra: dict[str, list[list]] | None = None) -> Path:
    wb = openpyxl.Workbook()
    ws = wb.active; ws.title = sheet
    for r in rows:
        ws.append(r)
    for name, data in (extra or {}).items():
        s = wb.create_sheet(name)
        for r in data:
            s.append(r)
    wb.save(path)
    return path


def build_all(d: Path) -> dict[str, Path]:
    f: dict[str, Path] = {}
    f["digital_pdf"] = write_pdf(d / "apex_0042.pdf", [invoice_lines(INVOICE_A)])
    f["two_invoice_pdf"] = write_pdf(d / "batch.pdf", [invoice_lines(INVOICE_A), invoice_lines(INVOICE_B)])
    f["wrong_total_pdf"] = write_pdf(d / "wrong_total.pdf", [invoice_lines(INVOICE_B, total="867.55")])

    scan = scanned(render(invoice_lines(INVOICE_B)))
    f["scanned_pdf"] = d / "riverstone_scan.pdf"
    scan.convert("RGB").save(f["scanned_pdf"], "PDF", resolution=300)
    f["photo_png"] = d / "riverstone_photo.png"
    scanned(render(invoice_lines(INVOICE_A)), angle=-2.0, seed=9).save(f["photo_png"])
    f["photo_jpg"] = d / "apex_photo.jpg"
    render(invoice_lines(INVOICE_A)).convert("RGB").save(f["photo_jpg"], quality=80)
    f["tiff"] = d / "two_page.tiff"
    a, b = render(invoice_lines(INVOICE_A)), render(invoice_lines(INVOICE_B))
    a.save(f["tiff"], save_all=True, append_images=[b], compression="tiff_lzw")

    head = ["Invoice No", "Invoice Date", "Vendor", "Customer", "Subtotal", "VAT", "Total", "Currency"]
    f["xlsx"] = write_xlsx(d / "register.xlsx", [
        ["Accounts payable register"], [],
        head,
        [INVOICE_A["number"], INVOICE_A["date"], INVOICE_A["supplier"], INVOICE_A["customer"], 365, 36.5, 401.5, "USD"],
        [INVOICE_B["number"], INVOICE_B["date"], INVOICE_B["supplier"], INVOICE_B["customer"], 645, 122.55, 800.00, "EUR"],
    ], extra={"Lines": [["Invoice No", "Description", "Qty", "Unit Price", "Amount"],
                        *[[INVOICE_A["number"], dsc, q, float(u), float(a)] for dsc, q, u, a in INVOICE_A["lines"]]]})
    f["csv"] = d / "export.csv"
    with open(f["csv"], "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, delimiter=";")
        w.writerow(["Bill No", "Date", "Supplier", "Net", "Tax", "Gross", "Currency"])
        w.writerow(["CSV-001", "14/03/2026", "Kestrel Consulting LLP", "1.000,00", "150,00", "1.150,00", "EUR"])
        w.writerow(["CSV-002", "15/03/2026", "Kestrel Consulting LLP", "200,00", "30,00", "230,00", "EUR"])

    f["truncated_pdf"] = d / "truncated.pdf"
    f["truncated_pdf"].write_bytes(f["digital_pdf"].read_bytes()[:300])
    f["fake_xlsx"] = d / "fake.xlsx"
    f["fake_xlsx"].write_text("this is not a spreadsheet")
    f["empty_png"] = d / "empty.png"
    f["empty_png"].write_bytes(b"")
    f["exe_as_pdf"] = d / "program.pdf"
    f["exe_as_pdf"].write_bytes(b"MZ\x90\x00" + bytes(200))
    return f
