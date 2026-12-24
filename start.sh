#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

if [ ! -d ".venv" ]; then
  echo "正在创建虚拟环境并安装依赖..."
  if command -v uv >/dev/null 2>&1; then
    uv venv .venv
    uv pip install --python .venv/bin/python -r requirements.txt
  else
    python3 -m venv .venv
    .venv/bin/pip install -r requirements.txt
  fi
fi

PORT="${PORT:-8765}"

# Cleanly stop any previous instance on the same port
OLD_PIDS="$(lsof -ti:"${PORT}" 2>/dev/null || true)"
if [ -n "${OLD_PIDS}" ]; then
  echo "正在关闭旧进程 (port ${PORT})..."
  kill -9 ${OLD_PIDS} 2>/dev/null || true
  sleep 0.5
fi

echo "🚀 BJTU 选课战役监控台启动中: http://127.0.0.1:${PORT}"

# Open browser automatically after short delay
(sleep 1.2 && open "http://127.0.0.1:${PORT}" >/dev/null 2>&1 || true) &

exec .venv/bin/uvicorn backend.main:app --host 127.0.0.1 --port "${PORT}" --timeout-graceful-shutdown 1
