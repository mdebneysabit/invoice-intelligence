"""Background processing: a job queue in PostgreSQL and the workers that run it.

Why not Redis/BullMQ: the queue lives in the same database as the data, so a
job and its results are written in one transaction and nothing can get out of
step. Workers claim jobs with SELECT ... FOR UPDATE SKIP LOCKED, so any number
of workers in any number of processes or machines can share the queue safely.
At much larger scale the same interface can sit on Redis, SQS or similar.

- Damaged or unsupported files fail at once (retrying cannot help).
- Other errors are retried with back-off (5 s, 20 s, 80 s ...) up to max_attempts.
- A job whose worker died is picked up again after STALE_JOB_MINUTES.
"""
from __future__ import annotations

import logging
import os
import socket
import threading
import time
import traceback
from pathlib import Path

from psycopg.types.json import Jsonb

from pipeline.detect import CorruptFile, UnsupportedFile
from pipeline.process import process_file

from . import repo
from .config import settings
from .db import connection

log = logging.getLogger("jobs")


def enqueue(conn, document_id, kind: str = "process") -> int:
    conn.execute("UPDATE jobs SET status = 'cancelled', updated_at = now() WHERE document_id = %s AND status = 'queued'",
                 (document_id,))
    row = conn.execute("""INSERT INTO jobs (document_id, kind, max_attempts) VALUES (%s, %s, %s) RETURNING id""",
                       (document_id, kind, settings.job_max_attempts)).fetchone()
    conn.execute("""UPDATE documents SET status = 'queued', stage = NULL, error = NULL, updated_at = now()
                    WHERE id = %s""", (document_id,))
    repo.event(conn, document_id, "queued", "info", f"job {row['id']} queued", job_id=row["id"])
    return row["id"]


def claim(worker_id: str) -> dict | None:
    with connection() as conn:
        return conn.execute(
            """UPDATE jobs SET status = 'running', attempts = attempts + 1, locked_by = %s, locked_at = now(),
                              updated_at = now()
               WHERE id = (SELECT id FROM jobs WHERE status = 'queued' AND run_after <= now()
                           ORDER BY run_after, id FOR UPDATE SKIP LOCKED LIMIT 1)
               RETURNING *""", (worker_id,)).fetchone()


def recover_stale() -> int:
    with connection() as conn:
        rows = conn.execute(
            """UPDATE jobs SET status = 'queued', locked_by = NULL, locked_at = NULL, updated_at = now(),
                              last_error = 'worker stopped before finishing; requeued'
               WHERE status = 'running' AND locked_at < now() - make_interval(mins => %s)
               RETURNING document_id""", (settings.stale_job_minutes,)).fetchall()
        for r in rows:
            conn.execute("UPDATE documents SET status = 'queued', updated_at = now() WHERE id = %s", (r["document_id"],))
        return len(rows)


def _fail(job: dict, message: str, permanent: bool) -> None:
    with connection() as conn:
        retry = not permanent and job["attempts"] < job["max_attempts"]
        if retry:
            delay = 5 * 4 ** (job["attempts"] - 1)
            conn.execute("""UPDATE jobs SET status = 'queued', run_after = now() + make_interval(secs => %s),
                            last_error = %s, locked_by = NULL, updated_at = now() WHERE id = %s""",
                         (delay, message, job["id"]))
            conn.execute("""UPDATE documents SET status = 'queued', stage = 'waiting to retry', error = %s,
                            updated_at = now() WHERE id = %s""", (message, job["document_id"]))
            repo.event(conn, job["document_id"], "retry", "failed",
                       f"attempt {job['attempts']} failed: {message}; retrying in {delay} s", job_id=job["id"])
        else:
            conn.execute("""UPDATE jobs SET status = 'failed', last_error = %s, locked_by = NULL, updated_at = now()
                            WHERE id = %s""", (message, job["id"]))
            conn.execute("""UPDATE documents SET status = 'failed', stage = NULL, error = %s, updated_at = now()
                            WHERE id = %s""", (message, job["document_id"]))
            repo.event(conn, job["document_id"], "failed", "failed", message, job_id=job["id"])


def run_job(job: dict, mode: str | None = None) -> None:
    doc_id = job["document_id"]
    with connection() as conn:
        doc = conn.execute("SELECT * FROM documents WHERE id = %s", (doc_id,)).fetchone()
        conn.execute("""UPDATE documents SET status = 'processing', stage = 'reading', pages_done = 0, error = NULL,
                        updated_at = now() WHERE id = %s""", (doc_id,))
        repo.event(conn, doc_id, "processing", "started", f"attempt {job['attempts']}", job_id=job["id"])
    if doc is None:
        return
    last = [0.0]

    def stage(name: str, done: int | None, total: int | None) -> None:
        now = time.monotonic()
        if now - last[0] < 0.5 and done != total:          # throttle progress writes
            return
        last[0] = now
        with connection() as c:
            repo.set_progress(c, doc_id, name, done, total)

    t0 = time.perf_counter()
    try:
        result = process_file(Path(doc["storage_path"]), doc["filename"], stage, mode)
    except (CorruptFile, UnsupportedFile) as e:
        _fail(job, str(e), permanent=True)
        return
    except Exception as e:  # noqa: BLE001
        log.error("job %s failed: %s", job["id"], traceback.format_exc())
        _fail(job, f"{type(e).__name__}: {e}", permanent=False)
        return
    t1 = time.perf_counter()
    with connection() as conn:
        repo.set_progress(conn, doc_id, "validating", None, None)
        ids = repo.save_result(conn, doc, result)
        t2 = time.perf_counter()
        repo.event(conn, doc_id, "reading", "done",
                   f"{len(result.pages)} page(s); " + ", ".join(
                       f"{m}: {sum(p.method == m for p in result.pages)}" for m in ("text_layer", "ocr", "sheet", "failed")
                       if any(p.method == m for p in result.pages)), result.timings.get("read_ms"), job["id"])
        repo.event(conn, doc_id, "extracting", "done", f"{len(ids)} invoice(s) found",
                   result.timings.get("extract_ms"), job["id"])
        repo.event(conn, doc_id, "validating", "done", None, int((t2 - t1) * 1000), job["id"])
        # The invoices are usable now; the semantic index is built next, inside the same job.
        ready_ms = int((t2 - t0) * 1000)
        timings = {**result.timings, "validate_ms": int((t2 - t1) * 1000), "total_ms": ready_ms, "index_ms": None}
        conn.execute("""UPDATE documents SET status = 'processed', stage = 'indexing', processed_at = now(),
                        timings = %s, updated_at = now() WHERE id = %s""", (Jsonb(timings), doc_id))
        repo.event(conn, doc_id, "processed", "done", f"results ready in {ready_ms / 1000:.1f} s", ready_ms, job["id"])
    try:
        with connection() as conn:
            n = repo.build_chunks(conn, doc_id)
            timings["index_ms"] = int((time.perf_counter() - t2) * 1000)
            repo.event(conn, doc_id, "indexing", "done", f"{n} search chunk(s)", timings["index_ms"], job["id"])
    except Exception as e:  # noqa: BLE001 - search indexing must not lose the extracted data
        log.error("indexing failed for %s: %s", doc_id, e)
        with connection() as conn:
            repo.event(conn, doc_id, "indexing", "failed", f"semantic index not built: {e}", None, job["id"])
    with connection() as conn:
        conn.execute("UPDATE documents SET stage = NULL, timings = %s, updated_at = now() WHERE id = %s",
                     (Jsonb(timings), doc_id))
        conn.execute("UPDATE jobs SET status = 'succeeded', locked_by = NULL, updated_at = now() WHERE id = %s",
                     (job["id"],))

class Workers:
    """Worker threads inside the API process. For more throughput, run extra
    worker processes with `python -m app.worker` (they share the same queue)."""

    def __init__(self, count: int):
        self.count = count
        self.stop = threading.Event()
        self.wake = threading.Event()
        self.threads: list[threading.Thread] = []
        self.base_id = f"{socket.gethostname()}:{os.getpid()}"

    def start(self) -> None:
        recovered = recover_stale()
        if recovered:
            log.warning("requeued %d stale job(s)", recovered)
        for i in range(self.count):
            t = threading.Thread(target=self._loop, args=(f"{self.base_id}:{i}",), daemon=True, name=f"worker-{i}")
            t.start()
            self.threads.append(t)

    def notify(self) -> None:
        self.wake.set()

    def _loop(self, worker_id: str) -> None:
        last_recover = time.monotonic()
        while not self.stop.is_set():
            try:
                job = claim(worker_id)
            except Exception as e:  # noqa: BLE001 - database briefly unavailable
                log.error("claim failed: %s", e)
                job = None
                self.stop.wait(2)
            if job:
                run_job(job)
                continue
            if time.monotonic() - last_recover > 60:
                recover_stale()
                if settings.retention_hours and worker_id.endswith(":0"):
                    from . import demo
                    demo.purge_expired()
                last_recover = time.monotonic()
            self.wake.wait(1.0)
            self.wake.clear()

    def shutdown(self) -> None:
        self.stop.set()
        self.wake.set()
        for t in self.threads:
            t.join(timeout=10)

