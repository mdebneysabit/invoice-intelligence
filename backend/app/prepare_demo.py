"""Process the demo samples ahead of time, e.g. while building a container image.

    DEMO_MODE=1 python -m app.prepare_demo

Creates the database under DATA_DIR, loads the samples, runs their jobs here (OCR, extraction,
indexing) and stops PostgreSQL cleanly. A server started later on the same DATA_DIR finds the
samples already processed, so a small or sleeping server doesn't redo that work on every start.
"""
from __future__ import annotations

import logging
import time

from . import db, demo, jobs
from .db import connection, init_schema


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    log = logging.getLogger("prepare_demo")
    init_schema()
    log.info("queued %d sample file(s)", demo.load_samples())
    t0 = time.monotonic()
    while time.monotonic() - t0 < 1800:
        job = jobs.claim("prepare")
        if job:
            jobs.run_job(job)
            continue
        with connection() as conn:          # retries wait for their back-off
            waiting = conn.execute("SELECT count(*) AS n FROM jobs WHERE status IN ('queued', 'running')").fetchone()["n"]
        if not waiting:
            break
        time.sleep(1)
    with connection() as conn:
        rows = conn.execute("SELECT filename, status FROM documents ORDER BY filename").fetchall()
    for r in rows:
        log.info("%-28s %s", r["filename"], r["status"])
    log.info("done in %.0f s", time.monotonic() - t0)
    while not db._pool.empty():
        db._pool.get_nowait().close()
    if db._server is not None:              # stop the embedded PostgreSQL so its files are consistent
        db._server.cleanup_mode = "stop"
        db._server.cleanup()


if __name__ == "__main__":
    main()
