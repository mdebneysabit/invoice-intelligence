"""Read PDFs and images into pages of text.

PDF pages with a text layer are read directly (fast). Pages without one
(scans) are rendered to an image and OCR'd, several pages in parallel.
A damaged page is recorded as a page error; the rest of the file still counts.
"""
from __future__ import annotations

import threading
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from PIL import Image, ImageOps, ImageSequence, UnidentifiedImageError

from .detect import CorruptFile
from .ocr import ocr_image

Image.MAX_IMAGE_PIXELS = 120_000_000          # refuse decompression bombs
MIN_TEXT_CHARS = 25                           # less than this on a PDF page means "scanned"

# pdfium is not thread-safe: one PDF is opened and rendered at a time in this process.
_PDFIUM_LOCK = threading.Lock()


@dataclass
class Page:
    page_no: int                       # 1-based
    text: str = ""
    method: str = "text_layer"         # text_layer | ocr | sheet | failed
    ocr_confidence: float | None = None
    sheet_name: str | None = None
    error: str | None = None
    notes: list[str] = field(default_factory=list)


Progress = Callable[[int, int], None]


def read_pdf(path: Path, ocr_threads: int, dpi: int, max_pages: int, progress: Progress | None = None) -> list[Page]:
    import pypdfium2 as pdfium

    with _PDFIUM_LOCK:
        try:
            pdf = pdfium.PdfDocument(str(path))
        except pdfium.PdfiumError as e:
            msg = str(e).lower()
            if "password" in msg:
                raise CorruptFile("The PDF is password-protected. Remove the password and upload it again.") from e
            raise CorruptFile(f"The PDF is damaged and cannot be opened ({str(e).rstrip('.')}).") from e
        n = len(pdf)
    try:
        if n == 0:
            raise CorruptFile("The PDF has no pages.")
        if n > max_pages:
            raise CorruptFile(f"The PDF has {n} pages; the limit is {max_pages}.")
        pages = [Page(i + 1) for i in range(n)]
        pending: deque[tuple[Page, Future]] = deque()
        done = 0

        def tick() -> None:
            nonlocal done
            done += 1
            if progress:
                progress(done, n)

        def finish(page: Page, fut: Future) -> None:
            try:
                r = fut.result()
                page.text, page.ocr_confidence, page.method = r.text, r.confidence, "ocr"
                page.notes = r.steps
            except Exception as e:  # noqa: BLE001 - one bad page must not stop the file
                page.method, page.error = "failed", f"OCR failed: {e}"
            tick()

        with ThreadPoolExecutor(max_workers=max(1, ocr_threads)) as pool:
            for i, page in enumerate(pages):
                img = None
                try:
                    with _PDFIUM_LOCK:          # pdfium calls only; OCR runs outside the lock
                        p = pdf[i]
                        tp = p.get_textpage()
                        text = (tp.get_text_range() or "").replace("\r\n", "\n").replace("\r", "\n")
                        tp.close()
                        if len(text.strip()) < MIN_TEXT_CHARS:
                            img = p.render(scale=dpi / 72, grayscale=True).to_pil()
                        p.close()
                except Exception as e:  # noqa: BLE001
                    page.method, page.error = "failed", f"page could not be read: {e}"
                    tick()
                    continue
                if img is None:
                    page.text = text
                    tick()
                else:
                    pending.append((page, pool.submit(ocr_image, img)))
                # keep only a few rendered pages in memory at once
                while len(pending) >= ocr_threads * 2:
                    finish(*pending.popleft())
            while pending:
                finish(*pending.popleft())
    finally:
        with _PDFIUM_LOCK:
            pdf.close()
    if all(p.method == "failed" for p in pages):
        raise CorruptFile("No page of the PDF could be read.")
    return pages


def read_image(path: Path, ocr_threads: int, progress: Progress | None = None) -> list[Page]:
    try:
        im = Image.open(path)
        frames = []
        for frame in ImageSequence.Iterator(im):
            f = ImageOps.exif_transpose(frame.copy())
            f.load()
            frames.append(f)
    except (UnidentifiedImageError, OSError, SyntaxError) as e:
        raise CorruptFile(f"The image is damaged or truncated and cannot be read ({e}).") from e
    except Image.DecompressionBombError as e:
        raise CorruptFile("The image is too large to process safely.") from e
    pages = [Page(i + 1, method="ocr") for i in range(len(frames))]
    with ThreadPoolExecutor(max_workers=max(1, min(ocr_threads, len(frames)))) as pool:
        futures = [pool.submit(ocr_image, f) for f in frames]
        for i, (page, fut) in enumerate(zip(pages, futures), start=1):
            try:
                r = fut.result()
                page.text, page.ocr_confidence, page.notes = r.text, r.confidence, r.steps
            except Exception as e:  # noqa: BLE001
                page.method, page.error = "failed", f"OCR failed: {e}"
            if progress:
                progress(i, len(pages))
    if all(p.method == "failed" for p in pages):
        raise CorruptFile("The image could not be read.")
    return pages
