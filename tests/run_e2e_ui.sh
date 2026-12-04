#!/bin/bash
# 前端交错操作 E2E 回归：启动真实 Flask 服务（含 SOLVE_DELAY）后用 jsdom 跑 tests/e2e_ui.js。
# 依赖：pip install -r requirements.txt；npm install --no-save jsdom（在仓库根目录或设置 NODE_PATH）
set -euo pipefail
cd "$(dirname "$0")/.."
PORT="${E2E_PORT:-8765}"
export JACQUARD_DB="$(mktemp -d)/e2e.db"
export SOLVE_DELAY="${SOLVE_DELAY:-1.0}"
export PORT
python3 -m app > "${TMPDIR:-/tmp}/jacquard-e2e-server.log" 2>&1 &
SERVER_PID=$!
trap 'kill $SERVER_PID 2>/dev/null || true' EXIT
for _ in $(seq 1 40); do
  curl -sf "http://127.0.0.1:${PORT}/api/patterns" >/dev/null && break
  sleep 0.25
done
JACQUARD_URL="http://127.0.0.1:${PORT}" node tests/e2e_ui.js
