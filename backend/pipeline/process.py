"""From one uploaded file to extracted invoices: read, split, extract.

A file can hold many invoices: a 1000-page PDF of invoices, or a spreadsheet
register with one row per invoice. PDFs and images are split into invoices
by invoice number (a page with a new number starts a new invoice; pages
without one continue the current invoice).
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from app.config import settings
from extraction.extract import extract_invoice
from extraction.models import Extraction
from extraction.normalize import normalize_invoice_number
from extraction.rules import find_invoice_number

from .detect import check_content
from .readers import Page, read_image, read_pdf
from .sheets import read_spreadsheet


@dataclass
class Segment:
    extraction: Extraction
    text: str
    page_from: int | None = None
    page_to: int | None = None
    sheet_name: str | None = None
    row_from: int | None = None
    row_to: int | None = None
    ocr_confidence: float | None = None


@dataclass
class Result:
    kind: str
    pages: list[Page]
    segments: list[Segment]
    notes: list[str] = field(default_factory=list)
    timings: dict[str, int] = field(default_factory=dict)   # milliseconds per stage


Stage = Callable[[str, int | None, int | None], None]   # (stage name, done, total)


def split_pages(pages: list[Page]) -> list[tuple[int, int]]:
    """Return (first, last) page indexes for each invoice in a run of pages."""
    spans: list[tuple[int, int]] = []
    start, current = None, None
    for i, p in enumerate(pages):
        if p.method == "failed":
            continue
        num = normalize_invoice_number(find_invoice_number(p.text)[0])
        if start is None:
            start, current = i, num
        elif num and num != current:
            if current is None and spans == [] and not _has_totals(pages[start:i]):
                # a cover page or letter before the first invoice: fold it into that invoice
                current = num
                continue
            spans.append((start, i - 1))
            start, current = i, num
    if start is not None:
        spans.append((start, len(pages) - 1))
    return spans


def _has_totals(pages: list[Page]) -> bool:
    return any("total" in p.text.lower() for p in pages)


def _mean_conf(pages: list[Page]) -> float | None:
    vals = [p.ocr_confidence for p in pages if p.ocr_confidence is not None]
    return round(sum(vals) / len(vals), 1) if vals else None


def process_file(path: Path, filename: str, stage: Stage | None = None, mode: str | None = None) -> Result:
    stage = stage or (lambda *_: None)
    t0 = time.perf_counter()
    kind = check_content(path, filename)
    timings: dict[str, int] = {}

    stage("reading", 0, None)
    if kind == "pdf":
        pages = read_pdf(path, settings.ocr_threads, settings.ocr_dpi, settings.max_pages,
                         lambda d, n: stage("reading", d, n))
    elif kind == "image":
        pages = read_image(path, settings.ocr_threads, lambda d, n: stage("reading", d, n))
    else:
        sheet = read_spreadsheet(path, kind, settings.max_sheet_rows)
        pages = sheet.pages
    t1 = time.perf_counter()
    timings["read_ms"] = int((t1 - t0) * 1000)

    segments: list[Segment] = []
    notes: list[str] = []
    if kind in ("pdf", "image"):
        spans = split_pages(pages)
        for n, (a, b) in enumerate(spans, start=1):
            stage("extracting", n - 1, len(spans))
            chunk = [p for p in pages[a:b + 1] if p.method != "failed"]
            text = "\n\f\n".join(p.text for p in chunk)
            conf = _mean_conf(chunk)
            ex = extract_invoice(text, conf, mode)
            segments.append(Segment(ex, text, pages[a].page_no, pages[b].page_no, ocr_confidence=conf))
        failed = [p.page_no for p in pages if p.method == "failed"]
        if failed:
            notes.append(f"{len(failed)} page(s) could not be read: {', '.join(map(str, failed[:20]))}")
    else:
        notes.extend(sheet.notes)
        for t in sheet.table_invoices:
            segments.append(Segment(t["extraction"], t["text"], sheet_name=t["sheet_name"],
                                    row_from=t["row_from"], row_to=t["row_to"]))
        for n, t in enumerate(sheet.text_sheets, start=1):
            stage("extracting", n - 1, len(sheet.text_sheets))
            ex = extract_invoice(t["text"], None, mode)
            # a sheet of notes or summaries is not an invoice: keep it searchable, but don't create a record
            if ex.get("invoice_number") or ex.get("total") is not None:
                segments.append(Segment(ex, t["text"], t["page_from"], t["page_to"], sheet_name=t["sheet_name"]))
    stage("extracting", len(segments), len(segments))
    timings["extract_ms"] = int((time.perf_counter() - t1) * 1000)
    if not segments:
        notes.append("No invoice was found in this file.")
    return Result(kind, pages, segments, notes, timings)
