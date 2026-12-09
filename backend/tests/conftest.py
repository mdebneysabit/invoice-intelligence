"""Shared test set-up.

Tests run against their own embedded PostgreSQL (under ~/.cache/invoice-intelligence-test),
use rules-only extraction (no network, no cost) and a hash embedder (no model download).
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("DATA_DIR", str(Path.home() / ".cache" / "invoice-intelligence-test"))
os.environ["EXTRACTOR"] = "rules"
os.environ["EMBEDDER"] = "hash"
os.environ["WORKERS"] = "0"          # tests run jobs themselves, one at a time
os.environ["OCR_THREADS"] = "2"
os.environ.pop("API_KEY", None)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402

from tests import samples  # noqa: E402


@pytest.fixture(scope="session")
def files(tmp_path_factory) -> dict[str, Path]:
    """A small set of real files of every supported type, built once per run."""
    return samples.build_all(tmp_path_factory.mktemp("samples"))
