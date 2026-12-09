"""Settings, read once from environment variables.

Every setting has a safe default so `./start.sh` works on a laptop with no
configuration. Production deployments override them (see README, "Configuration").
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name) or default)
    except ValueError:
        return default


def _list(name: str, default: str) -> list[str]:
    return [p.strip() for p in (os.environ.get(name) or default).split(",") if p.strip()]


HOME_CACHE = Path.home() / ".cache" / "invoice-intelligence"


@dataclass(frozen=True)
class Settings:
    # Storage. The embedded Postgres refuses data paths with spaces, so local
    # data lives under ~/.cache rather than inside the project folder.
    data_dir: Path = Path(os.environ.get("DATA_DIR") or HOME_CACHE)
    database_url: str = os.environ.get("DATABASE_URL", "")

    # Security
    api_key: str = os.environ.get("API_KEY", "")            # empty = no key needed (local dev only)
    cors_origins: list[str] = field(default_factory=lambda: _list(
        "CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173"))
    # Sites allowed to show the app in a frame, e.g. "https://huggingface.co". Empty = nobody.
    frame_ancestors: str = os.environ.get("FRAME_ANCESTORS", "")
    max_file_mb: int = _int("MAX_FILE_MB", 100)
    max_files_per_upload: int = _int("MAX_FILES_PER_UPLOAD", 50)
    max_pages: int = _int("MAX_PAGES", 2000)
    max_sheet_rows: int = _int("MAX_SHEET_ROWS", 200_000)

    # Processing
    workers: int = _int("WORKERS", 2)                       # background jobs at once, in the API process
    ocr_threads: int = _int("OCR_THREADS", max(2, (os.cpu_count() or 4) - 2))
    ocr_dpi: int = _int("OCR_DPI", 300)
    job_max_attempts: int = _int("JOB_MAX_ATTEMPTS", 3)
    stale_job_minutes: int = _int("STALE_JOB_MINUTES", 30)

    # AI extraction: "auto" uses Claude when credentials work, else rules.
    extractor: str = os.environ.get("EXTRACTOR", "auto")    # auto | rules | llm
    llm_model: str = os.environ.get("LLM_MODEL", "claude-opus-5-5")
    llm_effort: str = os.environ.get("LLM_EFFORT", "medium")
    llm_max_chars: int = _int("LLM_MAX_CHARS", 120_000)
    llm_fallbacks: str = os.environ.get("LLM_FALLBACKS", "default")  # "default" or "off"

    # Public demo: bundled sample files are loaded at start; uploads expire after retention_hours;
    # max_documents caps storage. Sample files cannot be deleted.
    demo_mode: bool = (os.environ.get("DEMO_MODE") or "").lower() in ("1", "true", "yes")
    retention_hours: int = _int("RETENTION_HOURS", 0)        # 0 = keep uploads forever
    max_documents: int = _int("MAX_DOCUMENTS", 0)            # 0 = no limit
    samples_dir: Path = Path(os.environ.get("SAMPLES_DIR") or Path(__file__).resolve().parents[2] / "deploy" / "samples")

    # Semantic search
    embedder: str = os.environ.get("EMBEDDER", "fastembed")  # fastembed | hash (tests)
    embed_model: str = os.environ.get("EMBED_MODEL", "BAAI/bge-small-en-v1.5")
    embed_batch: int = _int("EMBED_BATCH", 32)              # smaller = less memory (8 adds ~40 MB, 32 ~210 MB)
    embed_threads: int = _int("EMBED_THREADS", 0)           # 0 = let ONNX Runtime decide

    @property
    def files_dir(self) -> Path:
        return self.data_dir / "files"

    @property
    def models_dir(self) -> Path:
        return Path(os.environ.get("MODELS_DIR") or self.data_dir / "models")


settings = Settings()
