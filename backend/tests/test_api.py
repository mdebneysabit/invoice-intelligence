"""The REST API end to end: upload -> background job -> results -> review -> search."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import jobs
from app.config import settings
from app.db import reset_all
from app.main import app


def drain() -> int:
    """Run queued jobs the way a worker would, until none are left."""
    n = 0
    while (job := jobs.claim("test")) is not None:
        jobs.run_job(job, mode="rules")
        n += 1
    return n


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        reset_all()
        yield c


def upload(client, *paths, expect=202):
    r = client.post("/api/documents", files=[("files", (p.name, p.read_bytes())) for p in paths])
    assert r.status_code == expect, r.text
    return r.json()


def invoices(client, **params):
    return client.get("/api/invoices", params={"limit": 200, **params}).json()["items"]


def find(client, number, filename):
    return next(i for i in invoices(client, q=number) if i["filename"] == filename and i["invoice_number"] == number)


def detail(client, inv):
    return client.get(f"/api/invoices/{inv['id']}").json()


def codes(d):
    return {i["code"] for i in d["issues"]}


def test_health(client):
    h = client.get("/api/health").json()
    assert h["ok"] and h["database"] and not h["auth_required"]


def test_upload_validates_types_and_queues_jobs(client, files, tmp_path):
    docx = tmp_path / "letter.docx"; docx.write_bytes(b"PK\x03\x04 not really")
    r = upload(client, files["digital_pdf"], files["xlsx"], files["truncated_pdf"], docx)
    assert [a["filename"] for a in r["accepted"]] == ["apex_0042.pdf", "register.xlsx", "truncated.pdf"]
    assert r["rejected"][0]["filename"] == "letter.docx"
    for a in r["accepted"]:
        assert client.get(f"/api/documents/{a['id']}/status").json()["status"] == "queued"
    assert drain() == 3
    docs = {d["filename"]: d for d in client.get("/api/documents").json()["items"]}
    assert docs["apex_0042.pdf"]["status"] == "processed" and docs["apex_0042.pdf"]["invoice_count"] == 1
    assert docs["register.xlsx"]["invoice_count"] == 2
    bad = docs["truncated.pdf"]
    assert bad["status"] == "failed" and "damaged" in bad["error"]
    d = client.get(f"/api/documents/{bad['id']}").json()
    assert d["jobs"][0]["status"] == "failed" and d["jobs"][0]["attempts"] == 1     # damaged files are not retried


def test_nothing_accepted_is_a_400(client, tmp_path):
    f = tmp_path / "notes.txt"; f.write_text("hello")
    r = upload(client, f, expect=400)
    assert r["accepted"] == [] and "notes.txt" in r["rejected"][0]["filename"]


def test_results_with_evidence_and_cross_verification(client):
    d = detail(client, find(client, "INV-2026-0042", "apex_0042.pdf"))
    assert d["invoice"]["total"] == "401.50" and len(d["invoice"]["line_items"]) == 3
    assert d["fields"]["total"]["evidence"] and d["fields"]["total"]["confidence"] > 0.8
    assert "cross_verified" in codes(d)                       # the register agrees
    assert d["review_status"] == "auto_approved"


def test_pdf_and_register_disagree(client, files):
    upload(client, files["scanned_pdf"]); drain()
    scan = detail(client, find(client, "BL-7781", "riverstone_scan.pdf"))
    reg = detail(client, find(client, "BL-7781", "register.xlsx"))
    assert "cross_check_mismatch" in codes(scan) and "cross_check_mismatch" in codes(reg)
    assert scan["review_status"] == "needs_review"
    mismatch = next(i for i in scan["issues"] if i["code"] == "cross_check_mismatch")
    assert mismatch["details"]["other_invoice_id"] == reg["id"]


def test_correction_reruns_checks_on_both_sides_and_keeps_history(client):
    reg = find(client, "BL-7781", "register.xlsx")
    r = client.patch(f"/api/invoices/{reg['id']}", json={"fields": {"total": "767.55"}, "reason": "checked the PDF"})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["invoice"]["total"] == "767.55" and d["fields"]["total"]["source"] == "manual"
    assert "cross_check_mismatch" not in codes(d)
    assert d["corrections"][-1]["reason"] == "checked the PDF"
    scan = detail(client, find(client, "BL-7781", "riverstone_scan.pdf"))
    assert "cross_check_mismatch" not in codes(scan)             # the other file was re-checked too


def test_bad_corrections_are_refused(client):
    inv = find(client, "INV-2026-0042", "apex_0042.pdf")
    assert client.patch(f"/api/invoices/{inv['id']}", json={"fields": {"total": "lots"}}).status_code == 422
    assert client.patch(f"/api/invoices/{inv['id']}", json={"fields": {"invoice_date": "31/31/2026"}}).status_code == 422
    assert client.patch(f"/api/invoices/{inv['id']}", json={"fields": {}}).status_code == 400
    assert client.patch("/api/invoices/not-a-uuid", json={"fields": {"total": "1"}}).status_code == 404


def test_line_item_correction(client):
    inv = find(client, "INV-2026-0042", "apex_0042.pdf")
    lines = detail(client, inv)["invoice"]["line_items"][:2]
    d = client.patch(f"/api/invoices/{inv['id']}", json={"line_items": lines}).json()
    assert len(d["invoice"]["line_items"]) == 2 and "line_items_mismatch" in codes(d)


def test_duplicate_upload_is_flagged(client, files):
    r = upload(client, files["wrong_total_pdf"], files["two_invoice_pdf"]); drain()
    batch = find(client, "INV-2026-0042", "batch.pdf")
    assert "duplicate_invoice" in codes(detail(client, batch))
    wrong = detail(client, find(client, "BL-7781", "wrong_total.pdf"))
    assert {"total_mismatch", "cross_check_mismatch"} <= codes(wrong)


def test_review_decisions(client):
    inv = find(client, "BL-7781", "riverstone_scan.pdf")
    d = client.post(f"/api/invoices/{inv['id']}/review", json={"status": "approved", "reason": "ok"}).json()
    assert d["review_status"] == "approved" and d["corrections"][-1]["field"] == "review_status"
    assert client.post(f"/api/invoices/{inv['id']}/review", json={"status": "maybe"}).status_code == 422


def test_filters(client):
    assert all(i["review_status"] == "needs_review" for i in invoices(client, review_status="needs_review"))
    assert {i["filename"] for i in invoices(client, issue="duplicate_invoice")} >= {"batch.pdf"}
    big = invoices(client, min_total="700")
    assert big and all(float(i["total"]) >= 700 for i in big)
    assert all(i["currency"] == "EUR" for i in invoices(client, currency="eur"))
    assert invoices(client, supplier="riverstone") and not invoices(client, supplier="nobody at all")
    dated = invoices(client, date_from="2026-05-01", date_to="2026-05-31")
    assert dated and all(i["invoice_date"].startswith("2026-05") for i in dated)


@pytest.mark.parametrize("mode", ["keyword", "semantic", "hybrid"])
def test_search(client, mode):
    r = client.get("/api/search", params={"q": "toner cartridge", "mode": mode}).json()
    assert r["items"], mode
    if mode == "keyword":
        assert "<<" in r["items"][0]["snippet"] and r["items"][0]["invoice_number"]


def test_pages_file_and_history(client):
    doc = next(d for d in client.get("/api/documents").json()["items"] if d["filename"] == "riverstone_scan.pdf")
    d = client.get(f"/api/documents/{doc['id']}").json()
    assert d["pages"][0]["method"] == "ocr"
    stages = [e["stage"] for e in d["events"]]
    assert stages[-2:] == ["processed", "indexing"] and d["stage"] is None
    page = client.get(f"/api/documents/{doc['id']}/pages/1").json()
    assert "BL-7781" in page["text"]
    f = client.get(f"/api/documents/{doc['id']}/file")
    assert f.status_code == 200 and f.content[:4] == b"%PDF"
    assert client.get(f"/api/documents/{doc['id']}/pages/99").status_code == 404


def test_retry_failed_and_reprocess(client):
    r = client.post("/api/jobs/reprocess-failed").json()
    assert r["requeued"] == 1
    drain()
    doc = next(d for d in client.get("/api/documents").json()["items"] if d["filename"] == "apex_0042.pdf")
    assert client.post(f"/api/documents/{doc['id']}/reprocess").status_code == 202
    drain()
    d = client.get(f"/api/documents/{doc['id']}").json()
    assert d["status"] == "processed" and len(d["jobs"]) == 2


def test_delete_clears_duplicate_flags(client):
    docs = {d["filename"]: d for d in client.get("/api/documents").json()["items"]}
    assert client.delete(f"/api/documents/{docs['batch.pdf']['id']}").status_code == 200
    d = detail(client, find(client, "INV-2026-0042", "apex_0042.pdf"))
    assert "duplicate_invoice" not in codes(d)


def test_upload_size_limit(client, files):
    object.__setattr__(settings, "max_file_mb", 0)
    try:
        r = upload(client, files["digital_pdf"], expect=400)
        assert "limit" in r["rejected"][0]["error"]
    finally:
        object.__setattr__(settings, "max_file_mb", 100)


def test_api_key(client):
    object.__setattr__(settings, "api_key", "s3cret")
    try:
        assert client.get("/api/invoices").status_code == 401
        assert client.get("/api/invoices", headers={"X-API-Key": "wrong"}).status_code == 401
        assert client.get("/api/invoices", headers={"X-API-Key": "s3cret"}).status_code == 200
        assert client.get("/api/health").status_code == 200          # health stays open for load balancers
    finally:
        object.__setattr__(settings, "api_key", "")


def test_security_headers(client):
    r = client.get("/api/health")
    assert r.headers["x-content-type-options"] == "nosniff" and r.headers["x-frame-options"] == "DENY"


def test_temporary_errors_are_retried_with_backoff(client, files, monkeypatch):
    calls = []

    def flaky(*a, **k):
        calls.append(1)
        raise RuntimeError("disk hiccup")
    monkeypatch.setattr(jobs, "process_file", flaky)
    doc_id = upload(client, files["photo_jpg"])["accepted"][0]["id"]
    job = jobs.claim("test"); jobs.run_job(job, mode="rules")
    d = client.get(f"/api/documents/{doc_id}").json()
    assert d["status"] == "queued" and d["stage"] == "waiting to retry" and "disk hiccup" in d["error"]
    assert d["jobs"][0]["status"] == "queued" and d["jobs"][0]["attempts"] == 1
    assert jobs.claim("test") is None                       # not before the back-off delay
    monkeypatch.undo()
    from app.db import connection
    with connection() as conn:
        conn.execute("UPDATE jobs SET run_after = now() WHERE document_id = %s", (doc_id,))
    drain()
    d = client.get(f"/api/documents/{doc_id}").json()
    assert d["status"] == "processed" and d["jobs"][0]["attempts"] == 2 and d["error"] is None


def test_jobs_from_a_crashed_worker_are_recovered(client, files):
    from app.db import connection
    doc_id = upload(client, files["csv"])["accepted"][0]["id"]
    assert jobs.claim("worker-that-dies") is not None        # claimed, never finished
    with connection() as conn:
        conn.execute("UPDATE jobs SET locked_at = now() - interval '2 hours' WHERE document_id = %s", (doc_id,))
    assert jobs.recover_stale() == 1
    drain()
    assert client.get(f"/api/documents/{doc_id}").json()["status"] == "processed"


def test_demo_mode_samples_retention_and_limits(client, files, tmp_path):
    from app import demo
    from app.db import connection
    samples = tmp_path / "samples"; samples.mkdir()
    for key in ("digital_pdf", "csv"):
        (samples / files[key].name).write_bytes(files[key].read_bytes())
    (samples / "readme.txt").write_text("not a document")              # ignored: unsupported type
    old = {k: getattr(settings, k) for k in ("demo_mode", "samples_dir", "retention_hours", "max_documents")}
    try:
        for k, v in {"demo_mode": True, "samples_dir": samples, "retention_hours": 24}.items():
            object.__setattr__(settings, k, v)
        assert demo.load_samples() == 2
        assert demo.load_samples() == 0                                   # loaded once only
        drain()
        sample = next(d for d in client.get("/api/documents", params={"limit": 500}).json()["items"]
                      if d["filename"] == "export.csv")
        assert client.delete(f"/api/documents/{sample['id']}").status_code == 403
        assert client.get("/api/health").json()["demo"]["retention_hours"] == 24

        upload_id = upload(client, files["photo_jpg"])["accepted"][0]["id"]
        drain()
        with connection() as conn:     # age every document by two days
            conn.execute("UPDATE documents SET created_at = now() - interval '2 days'")
        assert demo.purge_expired() >= 1
        ids = {d["id"] for d in client.get("/api/documents", params={"limit": 500}).json()["items"]}
        assert upload_id not in ids and sample["id"] in ids              # uploads expire, samples stay

        total = client.get("/api/documents").json()["total"]
        object.__setattr__(settings, "max_documents", total)
        r = client.post("/api/documents", files=[("files", ("x.pdf", files["digital_pdf"].read_bytes()))])
        assert r.status_code == 429
    finally:
        for k, v in old.items():
            object.__setattr__(settings, k, v)


def test_framing_can_be_allowed_for_a_host(client):
    object.__setattr__(settings, "frame_ancestors", "https://huggingface.co")
    try:
        r = client.get("/api/health")
        assert "frame-ancestors 'self' https://huggingface.co" in r.headers["content-security-policy"]
        assert "x-frame-options" not in r.headers
        doc = client.get("/api/documents", params={"status": "processed", "limit": 1}).json()["items"][0]
        csp = client.get(f"/api/documents/{doc['id']}/file").headers["content-security-policy"]
        assert csp.startswith("sandbox") and "frame-ancestors" in csp       # the file stays sandboxed
    finally:
        object.__setattr__(settings, "frame_ancestors", "")
