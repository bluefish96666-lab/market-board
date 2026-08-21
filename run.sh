#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
if ! command -v uv >/dev/null 2>&1; then
  echo "需要 uv：https://docs.astral.sh/uv/" >&2
  exit 1
fi
uv sync --extra dev
exec uv run uvicorn app.main:app --host 127.0.0.1 --port 8787
