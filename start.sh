#!/usr/bin/env bash
# 一鍵啟動看盤網頁：預設 http://127.0.0.1:8765
set -euo pipefail
cd "$(dirname "$0")"
if [ ! -x .venv/bin/uvicorn ]; then
  echo "找不到 .venv，請先執行：python3 -m venv .venv && .venv/bin/pip install -r requirements.txt" >&2
  exit 1
fi
export TZ=Asia/Taipei
exec .venv/bin/uvicorn backend.main:app --host "${HOST:-127.0.0.1}" --port "${PORT:-8765}"
