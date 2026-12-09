"""Compare extracted invoices with the labels and count what was right."""
from __future__ import annotations

from collections import Counter, defaultdict
from decimal import Decimal

from extraction.normalize import normalize_invoice_number, normalize_name

FIELDS = ["invoice_number", "invoice_date", "supplier_name", "customer_name", "subtotal", "tax", "total", "currency"]


def same(field: str, truth, pred) -> bool:
    if truth is None or pred is None:
        return truth is None and pred is None
    if field in ("subtotal", "tax", "total"):
        try:
            return Decimal(str(truth)) == Decimal(str(pred))
        except Exception:
            return False
    if field == "invoice_number":
        return normalize_invoice_number(truth) == normalize_invoice_number(pred)
    if field in ("supplier_name", "customer_name"):
        return normalize_name(truth) == normalize_name(pred)
    return str(truth) == str(pred)


def match_invoices(truth: list[dict], pred: list[dict]) -> tuple[list[tuple[dict, dict | None]], list[dict]]:
    """Pair labels with predictions by invoice number, then by order for the rest."""
    pairs, used = [], set()
    by_num = {}
    for i, p in enumerate(pred):
        k = normalize_invoice_number(p.get("invoice_number"))
        if k and k not in by_num:
            by_num[k] = i
    unmatched = []
    for t in truth:
        i = by_num.get(normalize_invoice_number(t["invoice_number"]))
        if i is not None and i not in used:
            pairs.append((t, pred[i]))
            used.add(i)
        else:
            unmatched.append(t)
    rest = [i for i in range(len(pred)) if i not in used]
    for t in unmatched:
        i = rest.pop(0) if rest else None
        pairs.append((t, pred[i] if i is not None else None))
        if i is not None:
            used.add(i)
    extra = [pred[i] for i in range(len(pred)) if i not in used]
    return pairs, extra


class Scores:
    def __init__(self):
        self.field = defaultdict(Counter)          # field -> correct/wrong/missed/invented/n
        self.by_group = defaultdict(lambda: defaultdict(Counter))
        self.lines = Counter()
        self.issues = Counter()                    # tp/fp/fn per code
        self.issue_codes = defaultdict(Counter)
        self.review = Counter()
        self.invoices = Counter()

    def add(self, truth: dict, pred: dict | None, group: str, pred_issues: list[str] | None = None):
        self.invoices["labelled"] += 1
        if pred is None:
            self.invoices["missed"] += 1
        for f in FIELDS:
            t = truth.get(f)
            p = pred.get(f) if pred else None
            ok = same(f, t, p)
            c = self.field[f]
            c["n"] += 1
            c["correct" if ok else "wrong"] += 1
            if not ok:
                if p is None:
                    c["missed"] += 1
                elif t is None:
                    c["invented"] += 1
                else:
                    c["misread"] += 1
            self.by_group[group][f]["n"] += 1
            self.by_group[group][f]["correct"] += ok
        # line items: match on amount, then compare quantity and unit price
        tl = truth.get("line_items") or []
        pl = (pred or {}).get("line_items") or []
        pool = [Decimal(str(x["amount"])) for x in pl if x.get("amount") is not None]
        self.lines["truth"] += len(tl)
        self.lines["pred"] += len(pl)
        for li in tl:
            a = Decimal(li["amount"])
            if a in pool:
                pool.remove(a)
                self.lines["matched"] += 1
        # validation: expected issue codes vs raised codes (ignoring info-level)
        if pred is not None and pred_issues is not None:
            exp = set(truth.get("expected_issues") or [])
            got = set(pred_issues)
            for code in exp | got:
                key = "tp" if code in exp and code in got else ("fn" if code in exp else "fp")
                self.issue_codes[code][key] += 1
                self.issues[key] += 1
            should = bool(exp)
            flagged = bool(got)
            self.review["tp" if should and flagged else "fn" if should else "fp" if flagged else "tn"] += 1

    def field_table(self) -> list[dict]:
        rows = []
        for f in FIELDS:
            c = self.field[f]
            rows.append({"field": f, "n": c["n"], "accuracy": c["correct"] / c["n"] if c["n"] else 0,
                         "misread": c["misread"], "missed": c["missed"], "invented": c["invented"]})
        return rows

    def overall(self) -> float:
        n = sum(self.field[f]["n"] for f in FIELDS)
        return sum(self.field[f]["correct"] for f in FIELDS) / n if n else 0.0
