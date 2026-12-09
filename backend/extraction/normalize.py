"""Turn the text of amounts, dates, currencies and names into comparable values.

These functions never guess: when a value cannot be read with certainty they
return None (or say the reading is ambiguous) instead of a best effort.
"""
from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

CURRENCY_SYMBOLS = {"€": "EUR", "£": "GBP", "৳": "BDT", "₹": "INR", "¥": "JPY", "₩": "KRW", "₽": "RUB"}
CURRENCY_CODES = {
    "USD", "EUR", "GBP", "BDT", "INR", "JPY", "CNY", "CAD", "AUD", "SGD", "AED", "SAR", "CHF",
    "SEK", "NOK", "DKK", "NZD", "HKD", "MYR", "PKR", "LKR", "NPR", "THB", "ZAR", "KRW", "RUB",
}
CURRENCY_WORDS = {"taka": "BDT", "tk": "BDT", "rupees": "INR", "rs": "INR", "euro": "EUR", "euros": "EUR",
                  "dollars": "USD", "pounds": "GBP"}

# One money token: optional sign/bracket, optional currency, digits with grouping, optional decimals.
MONEY_RE = re.compile(
    r"(?<![\w./-])"                                   # not glued to a word, date or code
    r"(?P<neg>[-−(])?\s?"
    r"(?P<cur>[A-Z]{3}\s?|[$€£৳₹¥]\s?|Tk\.?\s?|Rs\.?\s?)?"
    r"(?P<num>\d{1,3}(?:[., ]\d{2,3})+(?:[.,]\d{1,2})?|\d+[.,]\d{1,2}|\d+)"
    r"(?P<close>\))?"
    r"(?![\w%/-]|\.\d)"                               # not a percentage, date or longer code
)


def parse_amount(text: str | float | int | Decimal | None) -> Decimal | None:
    """'1,234.56', '1.234,56', '৳ 12,34,567.00', '(45.00)', 1234.5 -> Decimal, else None."""
    if text is None:
        return None
    if isinstance(text, bool):
        return None
    if isinstance(text, (int, float, Decimal)):
        try:
            d = Decimal(str(text))
        except InvalidOperation:
            return None
        return d.quantize(Decimal("0.01")) if d.is_finite() else None
    s = str(text).strip()
    if not s:
        return None
    negative = s.startswith(("-", "−", "(")) and not s.startswith("(-")
    s = re.sub(r"[A-Za-z$€£৳₹¥()\s −+-]", "", s)
    if not s or not re.fullmatch(r"[\d.,']+", s) or not re.search(r"\d", s):
        return None
    s = s.replace("'", "")
    last_dot, last_comma = s.rfind("."), s.rfind(",")
    if last_dot >= 0 and last_comma >= 0:
        # The separator that comes last is the decimal point.
        if last_comma > last_dot:
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif last_comma >= 0:
        parts = s.split(",")
        if len(parts) > 2 or len(parts[1]) == 3:
            s = s.replace(",", "")                    # '1,234,567', '12,34,567', '1,234'
        elif len(parts[1]) in (1, 2):
            s = s.replace(",", ".")                   # '12,50' decimal comma
        else:
            s = s.replace(",", "")
    elif s.count(".") > 1:
        s = s.replace(".", "")                        # '1.234.567' European thousands
    try:
        value = Decimal(s)
    except InvalidOperation:
        return None
    if negative:
        value = -value
    return value.quantize(Decimal("0.01"))


def money_tokens(line: str) -> list[tuple[str, Decimal]]:
    """Every amount-looking token in a line, in order, as (raw text, value)."""
    return [(raw, value) for _, raw, value in money_spans(line)]


def money_spans(line: str) -> list[tuple[int, str, Decimal]]:
    """Like money_tokens, with the position where each token starts."""
    out = []
    for m in MONEY_RE.finditer(line):
        raw = m.group(0).strip()
        num = m.group("num")
        # Skip bare 4-digit years and long digit runs that are IDs, not money.
        if re.fullmatch(r"(19|20)\d\d", num) and not m.group("cur"):
            continue
        if re.fullmatch(r"\d{7,}", num):
            continue
        value = parse_amount(num)
        if value is not None:
            neg = m.group("neg")
            if neg in ("-", "−") or (neg == "(" and m.group("close")):
                value = -value
            out.append((m.start() + (len(m.group(0)) - len(m.group(0).lstrip())), raw, value))
    return out


MONTHS = {m.lower(): i for i, m in enumerate(
    ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], start=1)}
MONTHS.update({"sept": 9, "january": 1, "february": 2, "march": 3, "april": 4, "june": 6, "july": 7,
               "august": 8, "september": 9, "october": 10, "november": 11, "december": 12})
MONTH_RE = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"

DATE_PATTERNS = [
    # 2026-03-15, 2026/03/15, 2026.03.15
    ("ymd", re.compile(r"\b(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})\b")),
    # 15 March 2026, 15-Mar-2026, 15th Mar, 2026
    ("dMy", re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?[\s\-./]+({MONTH_RE})[a-z]*\.?[\s\-./,]+(\d{{4}})\b", re.I)),
    # March 15, 2026 / Mar 15 2026
    ("Mdy", re.compile(rf"\b({MONTH_RE})[a-z]*\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}})\b", re.I)),
    # 15/03/2026, 03-15-2026, 15.03.26
    ("dmy", re.compile(r"\b(\d{1,2})[-/.](\d{1,2})[-/.](\d{4}|\d{2})\b")),
]


def parse_date(text: str | date | datetime | None, prefer_day_first: bool = True) -> tuple[date | None, bool]:
    """Return (date, ambiguous). '03/04/2026' could be 3 April or 4 March, so it is flagged."""
    if text is None:
        return None, False
    if isinstance(text, datetime):
        return text.date(), False
    if isinstance(text, date):
        return text, False
    s = str(text).strip()
    for kind, rx in DATE_PATTERNS:
        m = rx.search(s)
        if not m:
            continue
        try:
            if kind == "ymd":
                return date(int(m[1]), int(m[2]), int(m[3])), False
            if kind == "dMy":
                return date(int(m[3]), MONTHS[m[2].lower()[:3] if m[2].lower()[:4] != "sept" else "sept"], int(m[1])), False
            if kind == "Mdy":
                return date(int(m[3]), MONTHS[m[1].lower()[:3] if m[1].lower()[:4] != "sept" else "sept"], int(m[2])), False
            a, b, y = int(m[1]), int(m[2]), int(m[3])
            if y < 100:
                y += 2000
            if a > 12 and b <= 12:
                return date(y, b, a), False
            if b > 12 and a <= 12:
                return date(y, a, b), False
            if a == b:
                return date(y, a, b), False
            d, mth = (a, b) if prefer_day_first else (b, a)
            return date(y, mth, d), True
        except (ValueError, KeyError):
            continue
    return None, False


def detect_currency(text: str) -> tuple[str | None, str | None, float]:
    """Return (ISO code, the text it came from, confidence). '$' alone is likely USD but not certain."""
    if not text:
        return None, None, 0.0
    codes = re.findall(r"\b(" + "|".join(sorted(CURRENCY_CODES)) + r")\b", text)
    if codes:
        top = max(set(codes), key=codes.count)
        return top, top, 0.95
    for sym, code in CURRENCY_SYMBOLS.items():
        if sym in text:
            return code, sym, 0.9
    m = re.search(r"\b(taka|tk|rupees|rs|euros?|dollars|pounds)\b\.?", text, re.I)
    if m:
        return CURRENCY_WORDS[m[1].lower()], m[0], 0.8
    if "$" in text:
        return "USD", "$", 0.6
    return None, None, 0.0


def normalize_invoice_number(value: str | None) -> str | None:
    if not value:
        return None
    s = re.sub(r"^(no\.?|nr\.?|#)\s*", "", str(value).strip(), flags=re.I)
    s = re.sub(r"[\s#\-/._:]", "", s).upper()   # "INV-2026/0042" and "INV 2026 0042" are the same invoice
    return s or None


COMPANY_SUFFIXES = r"\b(ltd|limited|inc|incorporated|llc|llp|co|corp|corporation|company|plc|gmbh|pvt|private|pte|sa|ag|bv)\b\.?"


def normalize_name(value: str | None) -> str | None:
    """'ACME Trading Co. Ltd.' and 'Acme Trading' compare equal."""
    if not value:
        return None
    s = unicodedata.normalize("NFKD", str(value)).encode("ascii", "ignore").decode().lower()
    s = s.replace("&", " and ")
    s = re.sub(COMPANY_SUFFIXES, " ", s)
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return " ".join(s.split()) or None


def squash(text: str) -> str:
    """Lower-case, single-spaced text, for checking that a quote appears in a document."""
    return " ".join(unicodedata.normalize("NFKC", text or "").lower().split())
