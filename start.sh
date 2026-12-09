#!/usr/bin/env bash
# One-command local start: builds the web app if needed, then serves API + UI on http://localhost:8000
set -euo pipefail
cd "$(dirname "$0")"
command -v tesseract >/dev/null || { echo "Tesseract is missing: brew install tesseract (macOS) or apt install tesseract-ocr"; exit 1; }
if [ ! -x .venv/bin/python ]; then
  python3 -m venv .venv
  .venv/bin/pip install -q -r backend/requirements-dev.txt
fi
if [ ! -d frontend/dist ]; then
  (cd frontend && npm ci && npm run build)
fi
cd backend
exec ../.venv/bin/uvicorn app.main:app --host "${HOST:-127.0.0.1}" --port "${PORT:-8000}"
