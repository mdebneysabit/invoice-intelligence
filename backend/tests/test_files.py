"""Every supported input type, read end to end (no database)."""
from decimal import Decimal

import pytest

from pipeline.detect import CorruptFile, UnsupportedFile, check_content, kind_for_name
from pipeline.process import process_file
from tests.samples import INVOICE_A, INVOICE_B


def run(path):
    return process_file(path, path.name, mode="rules")


def by_number(result):
    return {s.extraction.get("invoice_number"): s for s in result.segments}


def test_digital_pdf_uses_the_text_layer(files):
    r = run(files["digital_pdf"])
    assert [p.method for p in r.pages] == ["text_layer"]
    ex = r.segments[0].extraction
    assert ex.get("total") == Decimal("401.50") and len(ex.line_items) == 3


def test_one_pdf_with_two_invoices_is_split(files):
    segs = by_number(run(files["two_invoice_pdf"]))
    assert set(segs) == {"INV-2026-0042", "BL-7781"}
    assert (segs["BL-7781"].page_from, segs["BL-7781"].page_to) == (2, 2)


def test_scanned_pdf_goes_through_ocr(files):
    r = run(files["scanned_pdf"])
    assert r.pages[0].method == "ocr" and r.pages[0].ocr_confidence > 70
    ex = r.segments[0].extraction
    assert ex.get("invoice_number") == INVOICE_B["number"]
    assert ex.get("total") == Decimal(INVOICE_B["total"])


@pytest.mark.parametrize("key,number", [("photo_png", "INV-2026-0042"), ("photo_jpg", "INV-2026-0042")])
def test_photos(files, key, number):
    ex = run(files[key]).segments[0].extraction
    assert ex.get("invoice_number") == number
    assert ex.get("total") == Decimal(INVOICE_A["total"])


def test_multi_frame_tiff(files):
    r = run(files["tiff"])
    assert len(r.pages) == 2 and set(by_number(r)) == {"INV-2026-0042", "BL-7781"}


def test_xlsx_register_with_lines_sheet(files):
    segs = by_number(run(files["xlsx"]))
    a, b = segs["INV-2026-0042"].extraction, segs["BL-7781"].extraction
    assert a.get("total") == Decimal("401.50") and len(a.line_items) == 3
    assert b.get("total") == Decimal("800.00")          # the register's (wrong) value, read faithfully
    assert a.fields["total"].source == "table"


def test_csv_with_semicolons_and_european_numbers(files):
    segs = by_number(run(files["csv"]))
    assert segs["CSV-001"].extraction.get("total") == Decimal("1150.00")
    assert segs["CSV-001"].extraction.get("currency") == "EUR"
    assert str(segs["CSV-002"].extraction.get("invoice_date")) == "2026-03-15"


@pytest.mark.parametrize("key,error", [
    ("truncated_pdf", CorruptFile), ("fake_xlsx", CorruptFile), ("empty_png", CorruptFile), ("exe_as_pdf", CorruptFile),
])
def test_broken_files_fail_with_a_clear_message(files, key, error):
    with pytest.raises(error) as e:
        run(files[key])
    assert len(str(e.value)) > 15


def test_unsupported_types_are_refused():
    with pytest.raises(UnsupportedFile):
        kind_for_name("notes.docx")
    assert kind_for_name("SCAN.TIF") == "image"


def test_content_must_match_extension(files, tmp_path):
    png_named_pdf = tmp_path / "x.pdf"
    png_named_pdf.write_bytes(files["photo_png"].read_bytes())
    with pytest.raises((CorruptFile, UnsupportedFile), match="PNG"):
        check_content(png_named_pdf, "x.pdf")
