"""The shape of one extracted invoice.

Every field carries its value, a confidence from 0 to 1, the exact text it was
read from (evidence) and which extractor produced it. A field that could not be
found is None with confidence 0; it is never filled with a guess.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

FIELDS = ["invoice_number", "invoice_date", "supplier_name", "customer_name",
          "subtotal", "tax", "total", "currency"]
AMOUNT_FIELDS = {"subtotal", "tax", "total"}
REQUIRED_FIELDS = {"invoice_number", "invoice_date", "supplier_name", "total"}


@dataclass
class FieldValue:
    value: Any = None
    confidence: float = 0.0
    evidence: str | None = None
    source: str | None = None          # rules | llm | table | manual
    note: str | None = None            # e.g. "day/month order is ambiguous"

    def to_json(self) -> dict:
        return {"value": jsonable(self.value), "confidence": round(self.confidence, 3),
                "evidence": self.evidence, "source": self.source, "note": self.note}


@dataclass
class LineItem:
    description: str | None = None
    quantity: Decimal | None = None
    unit_price: Decimal | None = None
    amount: Decimal | None = None
    evidence: str | None = None

    def to_json(self) -> dict:
        return {k: jsonable(v) for k, v in asdict(self).items()}


@dataclass
class Extraction:
    fields: dict[str, FieldValue] = field(default_factory=lambda: {f: FieldValue() for f in FIELDS})
    line_items: list[LineItem] = field(default_factory=list)
    extractor: str = "rules"
    notes: list[str] = field(default_factory=list)   # e.g. "AI unavailable, used rules"
    usage: dict | None = None                        # AI token usage, when the AI ran

    def get(self, name: str) -> Any:
        return self.fields[name].value

    def to_json(self) -> dict:
        return {
            "fields": {k: v.to_json() for k, v in self.fields.items()},
            "line_items": [li.to_json() for li in self.line_items],
            "extractor": self.extractor,
            "notes": self.notes,
            "usage": self.usage,
        }

    @classmethod
    def from_json(cls, data: dict) -> "Extraction":
        ex = cls(extractor=data.get("extractor", "rules"), notes=list(data.get("notes", [])),
                 usage=data.get("usage"))
        for name in FIELDS:
            raw = (data.get("fields") or {}).get(name) or {}
            ex.fields[name] = FieldValue(
                value=from_jsonable(name, raw.get("value")), confidence=float(raw.get("confidence") or 0),
                evidence=raw.get("evidence"), source=raw.get("source"), note=raw.get("note"))
        for li in data.get("line_items") or []:
            ex.line_items.append(LineItem(
                description=li.get("description"), quantity=_dec(li.get("quantity")),
                unit_price=_dec(li.get("unit_price")), amount=_dec(li.get("amount")),
                evidence=li.get("evidence")))
        return ex

    def flat(self) -> dict:
        """The plain structured JSON the brief asks for: values only, plus line items."""
        out = {name: jsonable(fv.value) for name, fv in self.fields.items()}
        out["line_items"] = [li.to_json() for li in self.line_items]
        return out


def _dec(v) -> Decimal | None:
    if v is None or v == "":
        return None
    try:
        return Decimal(str(v))
    except Exception:
        return None


def jsonable(v):
    if isinstance(v, Decimal):
        return str(v)
    if isinstance(v, date):
        return v.isoformat()
    return v


def from_jsonable(name: str, v):
    if v is None:
        return None
    if name in AMOUNT_FIELDS:
        return _dec(v)
    if name == "invoice_date":
        try:
            return date.fromisoformat(str(v))
        except ValueError:
            return None
    return v
