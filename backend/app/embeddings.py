"""Text embeddings for semantic search.

Default: BAAI/bge-small-en-v1.5 via fastembed (ONNX, runs locally on CPU, 384
dimensions, ~65 MB download once). No document text leaves the machine.
EMBEDDER=hash gives a tiny deterministic stand-in for tests.
"""
from __future__ import annotations

import hashlib
import math
import re
import threading

from .config import settings

DIM = 384
_model = None
_lock = threading.Lock()


def _hash_vec(text: str) -> list[float]:
    v = [0.0] * DIM
    for tok in re.findall(r"\w+", text.lower()):
        h = int(hashlib.md5(tok.encode()).hexdigest(), 16)
        v[h % DIM] += 1.0 if (h >> 9) & 1 else -1.0
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def _fastembed():
    global _model
    with _lock:
        if _model is None:
            from fastembed import TextEmbedding
            settings.models_dir.mkdir(parents=True, exist_ok=True)
            _model = TextEmbedding(settings.embed_model, cache_dir=str(settings.models_dir),
                                   threads=settings.embed_threads or None)
        return _model


def embed_passages(texts: list[str]) -> list[list[float]]:
    if not texts:
        return []
    if settings.embedder == "hash":
        return [_hash_vec(t) for t in texts]
    # Embed each distinct text once, shortest first: batches of similar length waste
    # little time on padding, and repeated texts (the same item on many invoices) are free.
    unique = sorted(set(texts), key=len)
    vecs = dict(zip(unique, (v.tolist() for v in _fastembed().passage_embed(unique, batch_size=settings.embed_batch))))
    return [vecs[t] for t in texts]


def embed_query(text: str) -> list[float]:
    if settings.embedder == "hash":
        return _hash_vec(text)
    return next(iter(_fastembed().query_embed(text))).tolist()


def to_pg(vec: list[float]) -> str:
    return "[" + ",".join(f"{x:.6f}" for x in vec) + "]"
