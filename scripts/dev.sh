#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

cleanup() {
  for pid in $(jobs -p); do
    kill "$pid" 2>/dev/null || true
  done
}
trap cleanup EXIT INT TERM

cd "$PROJECT_DIR/backend"
umask 077
uv sync --locked
uv run uvicorn app.main:app \
  --host 127.0.0.1 \
  --port 8018 \
  --reload \
  --timeout-graceful-shutdown 2 &

cd "$PROJECT_DIR/frontend"
pnpm install --frozen-lockfile
pnpm dev --strictPort --host 127.0.0.1 &

wait
