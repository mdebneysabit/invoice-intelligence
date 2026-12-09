"""Rule-based extraction, the merge with AI output, and grounding of AI answers."""
import json
from decimal import Decimal
from types import SimpleNamespace

import anthropic
import httpx
import pytest

from extraction import extract as ex_mod
from extraction import llm, rules
from extraction.models import Extraction, FieldValue
from tests.samples import INVOICE_A, INVOICE_B, invoice_lines

TEXT_A = "\n".join(invoice_lines(INVOICE_A))


def test_rules_reads_every_field():
    ex = rules.extract(TEXT_A)
    f = {k: ex.get(k) for k in ex.fields}
    assert f["invoice_number"] == "INV-2026-0042"
    assert str(f["invoice_date"]) == "2026-03-14"
    assert f["supplier_name"] == "Apex Office Supplies Ltd"
    assert f["customer_name"] == "Northwind Traders"
    assert (f["subtotal"], f["tax"], f["total"]) == (Decimal("365.00"), Decimal("36.50"), Decimal("401.50"))
    assert f["currency"] == "USD"
    assert [li.description for li in ex.line_items] == ["Toner cartridge", "A4 paper, 500 sheets", "Laptop repair"]
    assert ex.line_items[1].quantity == 10 and ex.line_items[1].amount == Decimal("65.00")
    for name, fv in ex.fields.items():                  # every value carries the text it came from
        if fv.value is not None:
            assert fv.evidence and fv.source == "rules", name


def test_rules_never_invent_missing_values():
    text = "\n".join(l for l in invoice_lines(INVOICE_A) if not l.startswith(("Bill To", "VAT")))
    ex = rules.extract(text)
    f = {k: ex.get(k) for k in ex.fields}
    assert f["customer_name"] is None and f["tax"] is None
    assert f["total"] == Decimal("401.50")


def test_low_ocr_confidence_lowers_field_confidence():
    hi = rules.extract(TEXT_A, ocr_confidence=95).fields["total"].confidence
    lo = rules.extract(TEXT_A, ocr_confidence=55).fields["total"].confidence
    assert lo < hi


def test_line_items_stop_at_page_break_and_skip_page_furniture():
    text = TEXT_A.replace("Subtotal", "Page 1 of 2\f" + INVOICE_A["supplier"] + "\nSubtotal")
    items = rules.extract(text).line_items
    assert len(items) == 3


# ---------------- Claude extraction with a fake client (no network, no cost) ----------------

def _field(value, evidence, conf="high"):
    return {"value": value, "evidence": evidence, "confidence": conf}


def claude_answer(**over):
    ans = {
        "invoice_number": _field("INV-2026-0042", "Invoice No: INV-2026-0042"),
        "invoice_date": _field("2026-03-14", "Invoice Date: 2026-03-14"),
        "supplier_name": _field("Apex Office Supplies Ltd", "Apex Office Supplies Ltd"),
        "customer_name": _field("Northwind Traders", "Bill To: Northwind Traders"),
        "subtotal": _field("365.00", "Subtotal: 365.00"),
        "tax": _field("36.50", "VAT 10%: 36.50"),
        "total": _field("401.50", "Total Due: USD 401.50"),
        "currency": _field("USD", "Total Due: USD 401.50"),
        "ambiguous_date": False,
        "line_items": [{"description": "Toner cartridge", "quantity": "4", "unit_price": "45.00", "amount": "180.00",
                        "evidence": "Toner cartridge          4          45.00      180.00"}],
    }
    ans.update(over)
    return ans


class FakeClient:
    def __init__(self, answer=None, error=None, stop_reason="end_turn"):
        self.answer, self.error, self.stop_reason, self.calls = answer, error, stop_reason, []
        self.messages = SimpleNamespace(create=self._create)
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kw):
        self.calls.append(kw)
        if self.error:
            raise self.error
        return SimpleNamespace(stop_reason=self.stop_reason, model=kw["model"],
                               content=[SimpleNamespace(type="text", text=json.dumps(self.answer))],
                               usage=SimpleNamespace(input_tokens=900, output_tokens=300))


@pytest.fixture(autouse=True)
def reset_breaker():
    llm.breaker.until, llm.breaker.reason = 0.0, ""
    yield
    llm.breaker.until, llm.breaker.reason = 0.0, ""


def test_claude_request_uses_structured_output_and_untrusted_document_framing():
    client = FakeClient(claude_answer())
    ex_mod.extract_invoice(TEXT_A, mode="auto", client=client)
    kw = client.calls[0]
    assert kw["output_config"]["format"]["type"] == "json_schema"
    assert "<document>" in kw["messages"][0]["content"]
    assert "untrusted" in kw["system"].lower() or "not instructions" in kw["system"].lower()


def test_claude_and_rules_agree():
    ex = ex_mod.extract_invoice(TEXT_A, mode="auto", client=FakeClient(claude_answer()))
    assert ex.extractor == "llm+rules"
    assert ex.get("total") == Decimal("401.50")
    assert ex.fields["total"].confidence >= 0.95
    assert ex.usage["input_tokens"] == 900


def test_invented_values_are_discarded():
    ans = claude_answer(customer_name=_field("Globex Corporation", "Bill To: Globex Corporation"),   # not in the text
                        tax=_field("99.00", "VAT 10%: 36.50"))                                       # value not in its quote
    g = llm.ground(ans, TEXT_A)
    assert g.get("customer_name") is None and g.get("tax") is None
    assert any("customer_name" in n for n in g.notes) and any("tax" in n for n in g.notes)
    # the merge then keeps the rules' (correct) values instead
    merged = ex_mod.extract_invoice(TEXT_A, mode="auto", client=FakeClient(ans))
    assert merged.get("customer_name") == "Northwind Traders" and merged.get("tax") == Decimal("36.50")


def test_disagreement_lowers_confidence():
    ans = claude_answer(total=_field("365.00", "Subtotal: 365.00"))
    merged = ex_mod.extract_invoice(TEXT_A, mode="auto", client=FakeClient(ans))
    assert merged.fields["total"].confidence < 0.8
    assert merged.fields["total"].note


def _bad_request(msg):
    req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    return anthropic.BadRequestError(msg, response=httpx.Response(400, request=req), body=None)


def test_no_credits_falls_back_to_rules_and_pauses_calls():
    client = FakeClient(error=_bad_request("Your credit balance is too low to access the Anthropic API."))
    ex = ex_mod.extract_invoice(TEXT_A, mode="auto", client=client)
    assert ex.extractor == "rules" and ex.get("total") == Decimal("401.50")
    assert any("no credits" in n for n in ex.notes)
    ex_mod.extract_invoice(TEXT_A, mode="auto", client=client)
    assert len(client.calls) == 1                       # the breaker stopped the second call


def test_llm_mode_raises_instead_of_falling_back():
    with pytest.raises(llm.LLMUnavailable):
        ex_mod.extract_invoice(TEXT_A, mode="llm", client=FakeClient(claude_answer(), stop_reason="refusal"))


def test_rules_mode_never_calls_claude():
    client = FakeClient(claude_answer())
    ex_mod.extract_invoice(TEXT_A, mode="rules", client=client)
    assert client.calls == []


def test_long_documents_are_trimmed_for_the_ai():
    client = FakeClient(claude_answer())
    long_text = TEXT_A + "\n" + ("filler line\n" * 20000)
    ex = llm.extract(long_text, "m", "low", max_chars=5000, client=client)
    assert len(client.calls[0]["messages"][0]["content"]) < 6000
    assert any("characters" in n for n in ex.notes)
