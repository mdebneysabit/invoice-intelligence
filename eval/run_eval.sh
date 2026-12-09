#!/usr/bin/env bash
# Runs the evaluation against a fresh API + database on port 8002.
#   eval/run_eval.sh                    # held-out set, rules only (free)
#   EXTRACTOR=llm eval/run_eval.sh      # with Claude (uses API credits)
set -euo pipefail
cd "$(dirname "$0")/.."
DATA=${DATA:-eval/data_heldout}
EXTRACTOR=${EXTRACTOR:-rules}
NAME=${NAME:-heldout_${EXTRACTOR}}
EVAL_DIR="$HOME/.cache/invoice-intelligence-eval"
rm -rf "$EVAL_DIR"
export DATA_DIR="$EVAL_DIR" MODELS_DIR="${MODELS_DIR:-$HOME/.cache/invoice-intelligence/models}" EXTRACTOR
export WORKERS=${WORKERS:-4} CORS_ORIGINS=http://localhost:8002
(cd backend && exec ../.venv/bin/uvicorn app.main:app --port 8002 --log-level warning) &
API=$!
trap 'kill $API 2>/dev/null' EXIT
for _ in $(seq 60); do curl -sf localhost:8002/api/health >/dev/null && break; sleep 1; done
.venv/bin/python eval/run.py --api http://localhost:8002 --data "$DATA" --name "$NAME"
