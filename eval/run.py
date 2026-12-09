"""End-to-end evaluation through the REST API.

Uploads every file of a labelled set to a running API, waits for the background
jobs, reads back the extracted invoices and their validation issues, and compares
them with the labels. Writes eval/results/<name>.json and <name>.md.

    eval/run_eval.sh                      # starts a fresh API on port 8002 and runs this
    python eval/run.py --api http://localhost:8002 --data eval/data_heldout --name heldout_rules

Use a fresh database: duplicates and cross-checks are judged against everything stored.
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "eval")]
from metrics import FIELDS, Scores, match_invoices, same  # noqa: E402

INFO_CODES = {"cross_verified"}


def upload_all(api: httpx.Client, data: Path, labels: list[dict], batch: int) -> dict[str, dict]:
    """Returns label file -> {id, label}."""
    out = {}
    for i in range(0, len(labels), batch):
        chunk = labels[i:i + batch]
        files = [("files", (Path(f["file"]).name, (data / f["file"]).read_bytes())) for f in chunk]
        r = api.post("/api/documents", files=files)
        body = r.json()
        accepted = {a["filename"]: a["id"] for a in body.get("accepted", [])}
        rejected = {x["filename"]: x["error"] for x in body.get("rejected", [])}
        for f in chunk:
            name = Path(f["file"]).name
            out[f["file"]] = {"id": accepted.get(name), "rejected": rejected.get(name), "label": f}
    return out


def wait(api: httpx.Client, ids: set[str], timeout: float) -> float:
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        items = api.get("/api/documents", params={"limit": 500}).json()["items"]
        pending = [d for d in items if d["id"] in ids and (d["status"] in ("queued", "processing") or d["stage"] == "indexing")]
        if not pending:
            return time.monotonic() - t0
        done = len(ids) - len(pending)
        print(f"\r  {done}/{len(ids)} files done, {time.monotonic() - t0:5.0f} s", end="", flush=True)
        time.sleep(1.0)
    raise TimeoutError("documents still processing after the timeout")


def pct(a: int, b: int) -> float | None:
    return round(100 * a / b, 1) if b else None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default="http://localhost:8002")
    ap.add_argument("--data", type=lambda p: Path(p).resolve(), default=ROOT / "eval" / "data_heldout")
    ap.add_argument("--name", default="heldout")
    ap.add_argument("--api-key", default="")
    ap.add_argument("--batch", type=int, default=20)
    ap.add_argument("--timeout", type=float, default=3600)
    args = ap.parse_args()

    meta = json.loads((args.data / "labels.json").read_text())
    labels = meta["files"]
    api = httpx.Client(base_url=args.api, timeout=300, headers={"X-API-Key": args.api_key} if args.api_key else {})
    health = api.get("/api/health").json()
    print(f"API {args.api}: extractor {health['extractor']}, {health['workers']} workers")
    if api.get("/api/documents", params={"limit": 1}).json()["total"]:
        sys.exit("The API's database is not empty; start a fresh one (eval/run_eval.sh does).")

    t0 = time.monotonic()
    docs = upload_all(api, args.data, labels, args.batch)
    upload_s = time.monotonic() - t0
    ids = {d["id"] for d in docs.values() if d["id"]}
    print(f"uploaded {len(ids)} files in {upload_s:.1f} s; processing…")
    wall = wait(api, ids, args.timeout)
    print(f"\nall files finished {wall:.1f} s after the last upload")

    main_scores, stress_scores = Scores(), Scores()
    files_out, kind_stats = [], defaultdict(Counter)
    times = defaultdict(list)
    errors_seen = []
    for rel, d in docs.items():
        lab = d["label"]
        expect_fail = lab["expect"] == "fail"
        rec = {"file": rel, "variant": lab["variant"], "expected": lab["expect"]}
        if not d["id"]:
            rec.update(status="rejected", error=d["rejected"])
            ok = expect_fail
        else:
            doc = api.get(f"/api/documents/{d['id']}").json()
            rec.update(status=doc["status"], error=doc["error"], pages=doc["pages_total"],
                       ms=doc["timings"].get("total_ms") if doc["timings"] else None,
                       index_ms=doc["timings"].get("index_ms") if doc["timings"] else None,
                       attempts=doc["jobs"][0]["attempts"] if doc["jobs"] else None)
            ok = (doc["status"] == "failed") if expect_fail else (doc["status"] == "processed")
            if doc["status"] == "processed" and rec["ms"] is not None:
                times[lab["variant"]].append((rec["ms"], doc["pages_total"] or 1, rec["index_ms"] or 0))
            if doc["status"] == "processed":
                preds, pred_issues = [], {}
                for inv in doc["invoices"]:
                    det = api.get(f"/api/invoices/{inv['id']}").json()
                    flat = det["invoice"]
                    preds.append(flat)
                    pred_issues[id(flat)] = sorted({i["code"] for i in det["issues"] if i["code"] not in INFO_CODES})
                pairs, extra = match_invoices(lab["invoices"], preds)
                sc = stress_scores if lab["variant"] == "stress" else main_scores
                wrong = []
                for t, p in pairs:
                    sc.add(t, p, lab["variant"], pred_issues.get(id(p)) if p else None)
                    if p:
                        wrong += [f"{t['invoice_number']} {f}: expected {t.get(f)!r}, got {p.get(f)!r}"
                                  for f in FIELDS if not same(f, t.get(f), p.get(f))]
                        exp, got = set(t.get("expected_issues") or []), set(pred_issues.get(id(p)) or [])
                        if exp != got:
                            wrong.append(f"{t['invoice_number']} issues: expected {sorted(exp)}, raised {sorted(got)}")
                rec.update(invoices_found=len(preds), invoices_labelled=len(lab["invoices"]), extra_invoices=len(extra))
                if wrong:
                    errors_seen.append({"file": rel, "differences": wrong[:40]})
        rec["outcome_correct"] = ok
        kind_stats[lab["variant"]]["files"] += 1
        kind_stats[lab["variant"]]["correct_outcome"] += ok
        files_out.append(rec)

    def score_block(s: Scores) -> dict:
        iss = s.issues
        prec = pct(iss["tp"], iss["tp"] + iss["fp"])
        rec_ = pct(iss["tp"], iss["tp"] + iss["fn"])
        rv = s.review
        return {
            "invoices": dict(s.invoices),
            "field_accuracy_pct": round(100 * s.overall(), 2),
            "fields": [{**r, "accuracy": round(100 * r["accuracy"], 2)} for r in s.field_table()],
            "by_variant": {g: {f: pct(c["correct"], c["n"]) for f, c in fs.items()} for g, fs in s.by_group.items()},
            "line_items": {**dict(s.lines), "recall_pct": pct(s.lines["matched"], s.lines["truth"]),
                           "precision_pct": pct(s.lines["matched"], s.lines["pred"])},
            "issue_codes": {"precision_pct": prec, "recall_pct": rec_,
                            "per_code": {c: dict(v) for c, v in sorted(s.issue_codes.items())}},
            "review_flag": {**dict(rv), "recall_pct": pct(rv["tp"], rv["tp"] + rv["fn"]),
                            "precision_pct": pct(rv["tp"], rv["tp"] + rv["fp"])},
        }

    ok_files = [f for f in files_out if f["expected"] == "ok"]
    fail_files = [f for f in files_out if f["expected"] == "fail"]
    speed = {}
    for g, xs in times.items():
        ms = [m for m, _, _ in xs]
        pages = sum(p for _, p, _ in xs)
        speed[g] = {"files": len(xs), "median_s_per_file": round(statistics.median(ms) / 1000, 2),
                    "max_s_per_file": round(max(ms) / 1000, 2), "s_per_page": round(sum(ms) / 1000 / pages, 3),
                    "median_index_s": round(statistics.median(i for _, _, i in xs) / 1000, 2)}
    result = {
        "name": args.name, "dataset": str(args.data.relative_to(ROOT)), "seed": meta.get("seed"),
        "extractor": health["extractor"], "workers": health["workers"],
        "files": len(files_out),
        "processing_success_rate_pct": pct(sum(f["status"] == "processed" for f in ok_files), len(ok_files)),
        "processing_failure_rate_pct": pct(sum(f["status"] != "processed" for f in ok_files), len(ok_files)),
        "broken_files_rejected_pct": pct(sum(f["status"] in ("failed", "rejected") for f in fail_files), len(fail_files)),
        "wall_clock_s": round(upload_s + wall, 1),
        "speed": speed,
        "main": score_block(main_scores),
        "stress": score_block(stress_scores),
        "outcome_by_variant": {k: dict(v) for k, v in kind_stats.items()},
        "files_detail": files_out,
        "differences": errors_seen,
    }
    out = ROOT / "eval" / "results"
    out.mkdir(exist_ok=True)
    (out / f"{args.name}.json").write_text(json.dumps(result, indent=1, default=str))
    (out / f"{args.name}.md").write_text(render_md(result))
    print((out / f"{args.name}.md").read_text())


def render_md(r: dict) -> str:
    m, s = r["main"], r["stress"]
    lines = [f"# Evaluation: {r['name']}", "",
             f"- Dataset: `{r['dataset']}` (seed {r['seed']}), {r['files']} files",
             f"- Extractor: {r['extractor']}; {r['workers']} background workers",
             f"- Processing success rate (valid files): **{r['processing_success_rate_pct']}%**; "
             f"failure rate {r['processing_failure_rate_pct']}%",
             f"- Broken files rejected with an error: {r['broken_files_rejected_pct']}%",
             f"- Wall-clock time for the whole set: {r['wall_clock_s']} s", "",
             "## Field accuracy (all files except the 1000-page stress PDF)", "",
             f"{m['invoices'].get('labelled', 0)} labelled invoices, {m['invoices'].get('missed', 0)} not found. "
             f"Overall field accuracy **{m['field_accuracy_pct']}%**.", "",
             "| Field | Accuracy | Misread | Missed | Invented |", "|---|---:|---:|---:|---:|"]
    for f in m["fields"]:
        lines.append(f"| {f['field']} | {f['accuracy']}% | {f['misread']} | {f['missed']} | {f['invented']} |")
    lines += ["", "### By input type", "", "| Input | " + " | ".join(FIELDS) + " |", "|---|" + "---:|" * len(FIELDS)]
    for g, fs in sorted(m["by_variant"].items()):
        lines.append(f"| {g} | " + " | ".join(f"{fs.get(f)}" for f in FIELDS) + " |")
    li = m["line_items"]
    lines += ["", f"Line items: {li.get('matched', 0)} of {li.get('truth', 0)} found (recall {li['recall_pct']}%), "
              f"precision {li['precision_pct']}%.", "",
              "## Validation", "",
              f"Issue codes: precision {m['issue_codes']['precision_pct']}%, recall {m['issue_codes']['recall_pct']}%. "
              f"Review flag: recall {m['review_flag']['recall_pct']}%, precision {m['review_flag']['precision_pct']}%.", "",
              "| Code | Correct | Raised wrongly | Missed |", "|---|---:|---:|---:|"]
    for c, v in m["issue_codes"]["per_code"].items():
        lines.append(f"| {c} | {v.get('tp', 0)} | {v.get('fp', 0)} | {v.get('fn', 0)} |")
    lines += ["", "## Stress test (one 1000-page PDF)", "",
              f"{s['invoices'].get('labelled', 0)} invoices; field accuracy {s['field_accuracy_pct']}%; "
              f"line items {s['line_items'].get('matched', 0)}/{s['line_items'].get('truth', 0)}.", "",
              "## Speed (measured by the server)", "",
              "Time until a file's results are ready (read, extract, validate, save). Building its semantic-search",
              "index happens after that and is shown separately.", "",
              "| Input | Files | Median s/file | Max s/file | s/page | Median indexing s |", "|---|---:|---:|---:|---:|---:|"]
    for g, v in sorted(r["speed"].items()):
        lines.append(f"| {g} | {v['files']} | {v['median_s_per_file']} | {v['max_s_per_file']} | {v['s_per_page']} | {v['median_index_s']} |")
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    main()
