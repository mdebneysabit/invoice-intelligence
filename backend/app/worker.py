"""Run extra background workers in their own process: `python -m app.worker`.

They share the PostgreSQL job queue with the API process, so throughput grows
by adding processes (or machines) without any other change.
"""
from __future__ import annotations

import logging
import signal

from .config import settings
from .db import init_schema
from .jobs import Workers


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    init_schema()
    workers = Workers(max(1, settings.workers))
    workers.start()
    logging.info("worker process started with %d worker(s)", workers.count)
    signal.signal(signal.SIGTERM, lambda *_: workers.stop.set())
    try:
        workers.stop.wait()
    except KeyboardInterrupt:
        pass
    workers.shutdown()


if __name__ == "__main__":
    main()
