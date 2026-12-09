"""Database connections.

With DATABASE_URL set, connects to that PostgreSQL (it needs the pgvector
extension). Without it, starts an embedded PostgreSQL 16 with pgvector
(pip package pgserver) under DATA_DIR, so the app runs with no setup.
"""
from __future__ import annotations

import queue
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

import psycopg
from psycopg.rows import dict_row

from .config import settings

_uri: str | None = None
_server = None
_lock = threading.Lock()
_pool: "queue.LifoQueue[psycopg.Connection]" = queue.LifoQueue(maxsize=32)


def database_uri() -> str:
    global _uri, _server
    with _lock:
        if _uri:
            return _uri
        if settings.database_url:
            _uri = settings.database_url
        else:
            import pgserver  # local development only
            pgdata = settings.data_dir / "pg"
            if " " in str(pgdata):
                raise RuntimeError(f"DATA_DIR must not contain spaces (embedded Postgres limitation): {pgdata}")
            pgdata.mkdir(parents=True, exist_ok=True)
            _server = pgserver.get_server(str(pgdata), cleanup_mode=None)
            _uri = _server.get_uri()
        return _uri


def _connect() -> psycopg.Connection:
    return psycopg.connect(database_uri(), row_factory=dict_row, autocommit=False)


@contextmanager
def connection() -> Iterator[psycopg.Connection]:
    """A pooled connection; commits on success, rolls back on error."""
    try:
        conn = _pool.get_nowait()
        if conn.closed or conn.broken:
            conn = _connect()
    except queue.Empty:
        conn = _connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except psycopg.Error:
            pass
        raise
    finally:
        if not conn.closed and not conn.broken:
            try:
                _pool.put_nowait(conn)
            except queue.Full:
                conn.close()


def init_schema() -> None:
    sql = (Path(__file__).parent / "schema.sql").read_text()
    with connection() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(42)")   # two processes starting at once
        conn.execute(sql)


def reset_all() -> None:
    """Delete every row (tests only)."""
    with connection() as conn:
        conn.execute("TRUNCATE documents, jobs, processing_events CASCADE")
