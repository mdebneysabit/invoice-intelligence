"""Work out what a file really is from its first bytes, not from its name."""
from __future__ import annotations

import zipfile
from pathlib import Path

ALLOWED_EXTENSIONS = {".pdf": "pdf", ".jpg": "image", ".jpeg": "image", ".png": "image", ".tif": "image",
                      ".tiff": "image", ".xlsx": "spreadsheet", ".xls": "spreadsheet", ".csv": "csv"}


class UnsupportedFile(Exception):
    """The file type is not accepted, or its content does not match its name."""


class CorruptFile(Exception):
    """The file is the right type but cannot be read (damaged, truncated, password-protected)."""


def sniff(head: bytes) -> str | None:
    if b"%PDF-" in head[:1024]:
        return "pdf"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if head.startswith((b"II*\x00", b"MM\x00*")):
        return "tiff"
    if head.startswith(b"PK\x03\x04"):
        return "zip"
    if head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        return "ole"
    return None


def kind_for_name(filename: str) -> str:
    ext = Path(filename).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise UnsupportedFile(f"'{ext or 'no extension'}' files are not accepted. "
                              "Upload PDF, JPG, PNG, TIFF, XLSX, XLS or CSV.")
    return ALLOWED_EXTENSIONS[ext]


def check_content(path: Path, filename: str) -> str:
    """Return the document kind, or raise if the bytes don't match the extension."""
    kind = kind_for_name(filename)
    ext = Path(filename).suffix.lower()
    with open(path, "rb") as f:
        head = f.read(2048)
    if not head:
        raise CorruptFile("The file is empty.")
    found = sniff(head)
    expected = {".pdf": {"pdf"}, ".jpg": {"jpeg"}, ".jpeg": {"jpeg"}, ".png": {"png"}, ".tif": {"tiff"},
                ".tiff": {"tiff"}, ".xlsx": {"zip"}, ".xls": {"ole"}, ".csv": {None}}[ext]
    if found not in expected:
        if ext == ".csv":
            raise UnsupportedFile(f"This .csv file is really a {found.upper()} file.")
        if found is None and ext in (".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".xlsx", ".xls"):
            raise CorruptFile(f"The file is named {ext} but its content is not a valid {ext[1:].upper()} file "
                              "(it may be damaged or renamed).")
        raise UnsupportedFile(f"The file is named {ext} but its content is a {found.upper()} file.")
    if ext == ".xlsx":
        try:
            with zipfile.ZipFile(path) as z:
                if "xl/workbook.xml" not in z.namelist():
                    raise UnsupportedFile("This .xlsx file is a ZIP archive but not an Excel workbook.")
        except zipfile.BadZipFile as e:
            raise CorruptFile("The .xlsx file is damaged and cannot be opened.") from e
    if ext == ".csv" and b"\x00" in head:
        raise UnsupportedFile("This .csv file contains binary data, not text.")
    return kind
