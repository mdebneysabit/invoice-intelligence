from datetime import date
from decimal import Decimal

import pytest

from extraction.normalize import (detect_currency, money_tokens, normalize_invoice_number, normalize_name,
                                  parse_amount, parse_date)


@pytest.mark.parametrize("raw,expected", [
    ("1,234.56", "1234.56"), ("1.234,56", "1234.56"), ("1 234,56", "1234.56"), ("12,34,567.00", "1234567.00"),
    ("(150.00)", "-150.00"), ("-42", "-42"), ("USD 99.90", "99.90"), ("€ 7,50", "7.50"), ("9.472,92", "9472.92"),
    ("1,000", "1000"), (42, "42"), ("", None), ("abc", None), (None, None),
])
def test_parse_amount(raw, expected):
    got = parse_amount(raw)
    assert got == (Decimal(expected) if expected is not None else None)


def test_money_tokens_skip_dates_years_and_percentages():
    vals = [v for _, v in money_tokens("VAT 15% on 2026-03-14: 1,200.00 and 30.5")]
    assert Decimal("1200.00") in vals and Decimal("30.5") in vals
    assert Decimal("15") not in vals and Decimal("2026") not in vals


@pytest.mark.parametrize("raw,expected,ambiguous", [
    ("2026-03-14", date(2026, 3, 14), False),
    ("14/03/2026", date(2026, 3, 14), False),
    ("03/04/2026", date(2026, 4, 3), True),      # day first by default, flagged
    ("Mar 14, 2026", date(2026, 3, 14), False),
    ("14-Mar-2026", date(2026, 3, 14), False),
    ("not a date", None, False),
])
def test_parse_date(raw, expected, ambiguous):
    d, amb = parse_date(raw)
    assert d == expected
    if expected:
        assert amb is ambiguous


def test_currency_detection():
    assert detect_currency("Total Due: EUR 100")[0] == "EUR"
    assert detect_currency("Amount ৳ 5,000")[0] == "BDT"
    code, _, conf = detect_currency("Total $ 5.00")
    assert code == "USD" and conf < 0.8            # a bare $ could be other dollars
    assert detect_currency("no money here")[0] is None


def test_normalisers():
    assert normalize_invoice_number(" inv-2026/0042 ") == normalize_invoice_number("INV 2026 0042")
    assert normalize_name("Apex Office Supplies Ltd.") == normalize_name("APEX OFFICE SUPPLIES LIMITED")
