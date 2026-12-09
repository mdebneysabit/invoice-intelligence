"""Public demo support: bundled sample files, and deleting old uploads.

With DEMO_MODE=1 the sample files in deploy/samples are loaded when the server starts (if they aren't
there yet), so a visitor sees results straight away. With RETENTION_HOURS set, uploads older than that
are deleted; samples are kept.
"""
from __future__ import annotations

import hashlib
import logging
import shutil
import uuid
from pathlib import Path

from pipeline.detect import UnsupportedFile, kind_for_name

from . import jobs, repo
from .config import settings
from .db import connection

log = logging.getLogger("demo")
SAMPLE = "sample"          # documents.uploaded_by for bundled samples


def load_samples() -> int:
    src = settings.samples_dir
    if not src.is_dir():
        log.warning("demo mode, but no samples folder at %s", src)
        return 0
    settings.files_dir.mkdir(parents=True, exist_ok=True)
    n = 0
    with connection() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(43)")       # two processes starting at once
        have = {r["filename"] for r in conn.execute(
            "SELECT filename FROM documents WHERE uploaded_by = %s", (SAMPLE,)).fetchall()}
        for f in sorted(src.iterdir()):
            if f.name.startswith(".") or f.name in have:
                continue
            try:
                kind = kind_for_name(f.name)
            except UnsupportedFile:
                continue
            dest = settings.files_dir / f"{uuid.uuid4()}{f.suffix.lower()}"
            shutil.copyfile(f, dest)
            data = dest.read_bytes()
            doc = repo.create_document(conn, filename=f.name, kind=kind, content_type=None, size=len(data),
                                       sha256=hashlib.sha256(data).hexdigest(), storage_path=str(dest),
                                       uploaded_by=SAMPLE)
            jobs.enqueue(conn, doc["id"])
            n += 1
    return n


def purge_expired() -> int:
    """Delete uploads older than RETENTION_HOURS (not samples, not ones being processed)."""
    if not settings.retention_hours:
        return 0
    paths = []
    with connection() as conn:
        ids = [r["id"] for r in conn.execute(
            """SELECT id FROM documents WHERE uploaded_by IS DISTINCT FROM %s AND status <> 'processing'
               AND created_at < now() - make_interval(hours => %s)""",
            (SAMPLE, settings.retention_hours)).fetchall()]
        for doc_id in ids:
            path = repo.delete_document(conn, doc_id)
            if path:
                paths.append(path)
    for p in paths:
        Path(p).unlink(missing_ok=True)
    if paths:
        log.info("deleted %d upload(s) older than %d h", len(paths), settings.retention_hours)
    return len(paths)
