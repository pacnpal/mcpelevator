#!/usr/bin/env bash
# The populated demo has already received client traffic. Capture first run
# against a second, empty local instance for the lifetime of shot-scraper.
set -euo pipefail
if curl -fsS http://127.0.0.1:8081/api/health >/dev/null 2>&1; then
  echo "Port 8081 is already serving an installation." >&2
  exit 1
fi
data_dir="$(mktemp -d)"
MCPE_DATA_DIR="$data_dir" MCPE_CONTROL_MCP=false MCPE_CATALOG_MIRROR=false MCPE_PORT=8081 \
  backend/.venv/bin/uvicorn --app-dir backend app.main:app --host 127.0.0.1 --port 8081 >"$data_dir/server.log" 2>&1 &
fresh_pid=$!
trap 'kill "$fresh_pid" 2>/dev/null || true; wait "$fresh_pid" 2>/dev/null || true; rm -rf "$data_dir"' EXIT
for _ in {1..60}; do
  if ! kill -0 "$fresh_pid" 2>/dev/null; then cat "$data_dir/server.log" >&2; exit 1; fi
  if curl -fsS http://127.0.0.1:8081/api/health >/dev/null 2>&1; then break; fi
  sleep 1
done
kill -0 "$fresh_pid"
shot-scraper multi shots.yml --retina --fail
