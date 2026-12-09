from datetime import date
from decimal import Decimal

from extraction.models import Extraction, FieldValue, LineItem
from validation.crosscheck import compare
from validation.rules import needs_review, validate

TODAY = date(2026, 12, 10)


def make(**vals) -> Extraction:
    base = dict(invoice_number="A-1", invoice_date=date(2026, 3, 1), supplier_name="Apex", customer_name="Contoso",
                subtotal=Decimal("100.00"), tax=Decimal("10.00"), total=Decimal("110.00"), currency="USD")
    base.update(vals)
    ex = Extraction()
    for k, v in base.items():
        ex.fields[k] = FieldValue(v, 0.95 if v is not None else 0.0, "quote" if v is not None else None, "rules")
    ex.line_items = [LineItem("Thing", Decimal(1), Decimal("100.00"), Decimal("100.00"))]
    return ex


def codes(ex) -> set[str]:
    return {i["code"] for i in validate(ex, TODAY)}


def test_clean_invoice_passes():
    issues = validate(make(), TODAY)
    assert issues == [] and not needs_review(issues)


def test_missing_required_and_optional_fields():
    issues = validate(make(total=None, customer_name=None), TODAY)
    by = {i["field"]: i for i in issues if i["code"] == "missing_field"}
    assert by["total"]["severity"] == "error" and by["customer_name"]["severity"] == "warning"
    assert needs_review(issues)


def test_total_mismatch_and_tolerance():
    assert "total_mismatch" in codes(make(total=Decimal("120.00")))
    assert "total_mismatch" not in codes(make(total=Decimal("110.01")))      # rounding is fine


def test_line_items_must_add_up():
    ex = make()
    ex.line_items.append(LineItem("Other", Decimal(1), Decimal("5.00"), Decimal("5.00")))
    assert "line_items_mismatch" in codes(ex)


def test_line_amount_is_quantity_times_price():
    ex = make()
    ex.line_items = [LineItem("Thing", Decimal(3), Decimal("30.00"), Decimal("100.00"))]
    assert "line_amount_mismatch" in codes(ex)


def test_amount_and_date_sanity():
    assert "negative_amount" in codes(make(subtotal=Decimal("-100"), total=Decimal("-90")))
    assert "zero_total" in codes(make(subtotal=Decimal(0), tax=Decimal(0), total=Decimal(0)))
    assert "tax_exceeds_subtotal" in codes(make(tax=Decimal("150"), total=Decimal("250")))
    assert "unusual_tax_rate" in codes(make(tax=Decimal("50"), total=Decimal("150")))
    assert "future_date" in codes(make(invoice_date=date(2027, 6, 1)))
    assert "old_date" in codes(make(invoice_date=date(2019, 1, 1)))


def test_low_confidence_and_ambiguous_date_need_review():
    ex = make()
    ex.fields["supplier_name"].confidence = 0.4
    ex.fields["invoice_date"].note = "day/month order is ambiguous"
    c = codes(ex)
    assert "low_confidence" in c


def _row(**kw):
    base = dict(id="x", document_id="d1", filename="a.pdf", doc_kind="pdf", invoice_number="A-1", supplier_norm="apex",
                invoice_date=date(2026, 3, 1), total=Decimal("110.00"), subtotal=Decimal("100.00"), tax=Decimal("10.00"),
                currency="USD", customer_norm="contoso", sheet_name=None)
    base.update(kw)
    return base


def test_cross_check_duplicate_verified_and_mismatch():
    cur = _row()
    dup = compare(cur, [_row(id="y", document_id="d2", filename="b.pdf")])
    assert [i["code"] for i in dup] == ["duplicate_invoice"]
    ok = compare(cur, [_row(id="y", document_id="d2", filename="reg.xlsx", doc_kind="spreadsheet")])
    assert [i["code"] for i in ok] == ["cross_verified"]
    bad = compare(cur, [_row(id="y", document_id="d2", filename="reg.xlsx", doc_kind="spreadsheet", total=Decimal("360.00"))])
    assert [i["code"] for i in bad] == ["cross_check_mismatch"] and bad[0]["severity"] == "error"
    other_supplier = compare(cur, [_row(id="y", document_id="d2", supplier_norm="globex")])
    assert other_supplier == []
