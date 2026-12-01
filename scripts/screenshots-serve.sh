#!/usr/bin/env bash
# Boot the backend (which serves the built SPA + the /api control plane) on
# 127.0.0.1:8080 and seed a demo set of servers, so shot-scraper can capture a
# populated UI instead of an empty first-run state.
#
# Used by .github/workflows/screenshots.yml. Also runnable locally to regenerate
# the screenshots by hand:
#
#   make build                                   # -> frontend/build
#   cd backend && uv sync && cd ..
#   bash scripts/screenshots-serve.sh            # backend up + demo servers seeded
#   shot-scraper multi shots.yml --retina        # writes docs/screenshots/*.png
#
# The backend is left running in the background on purpose (the caller takes the
# screenshots, then the job/VM tears it down). A throwaway SQLite dir is used so
# runs start from a clean slate and never touch the repo.
set -euo pipefail

PORT="${MCPE_SCREENSHOT_PORT:-8080}"
BASE="http://127.0.0.1:${PORT}"

# shots.yml targets http://localhost:8080. If the port is overridden here the
# shots would still scrape :8080, so warn rather than fail silently.
if [ "${PORT}" != "8080" ]; then
  echo "WARNING: MCPE_SCREENSHOT_PORT=${PORT}, but shots.yml targets port 8080." >&2
  echo "         Update shots.yml to match or the capture will hit the wrong server." >&2
fi

# Refuse to start if something already serves the port. On a repeat local run the
# old backend would keep answering health checks while our new uvicorn fails to
# bind, and we'd seed the stale process's database instead.
if curl -fsS "${BASE}/api/health" >/dev/null 2>&1; then
  echo "ERROR: something already serves ${BASE} — stop the leftover backend first." >&2
  exit 1
fi

DATA_DIR="$(mktemp -d)"
export MCPE_DATA_DIR="$DATA_DIR"

echo "==> Starting backend on ${BASE} (data dir: ${DATA_DIR})"
# No subshell: back-grounding inside one hides the job from this shell so disown
# can't detach it. nohup keeps the server alive past this step (each Actions
# `run:` is its own shell); disown drops it from the job table so the shell won't
# signal it on exit. cwd must be backend/ (frontend_dir is ../frontend/build).
pushd backend >/dev/null
MCPE_RESTART_BUDGET=1 nohup uv run uvicorn app.main:app --host 127.0.0.1 --port "${PORT}" \
  >/tmp/mcpe-backend.log 2>&1 &
BACKEND_PID=$!
disown "${BACKEND_PID}"
popd >/dev/null
echo "${BACKEND_PID}" >/tmp/mcpe-backend.pid

echo "==> Waiting for the control plane to answer"
for _ in $(seq 1 60); do
  if ! kill -0 "${BACKEND_PID}" 2>/dev/null; then
    echo "backend exited before answering:" >&2; cat /tmp/mcpe-backend.log >&2; exit 1
  fi
  if curl -fsS "${BASE}/api/health" >/dev/null 2>&1; then break; fi
  sleep 1
done
curl -fsS "${BASE}/api/health" >/dev/null || { echo "backend never came up" >&2; cat /tmp/mcpe-backend.log >&2; exit 1; }

echo "==> Seeding demo servers"
seed() { curl -fsS -X POST "${BASE}/api/servers" -H 'content-type: application/json' -d "$1" >/dev/null; }
# A deliberate mix: four that start cleanly (running) — two npx, one uvx, one
# remote — and one left disabled (Stopped).
seed '{"name":"Memory","runner":"npx","command":"npx","args":["-y","@modelcontextprotocol/server-memory"],"enabled":true}'
seed '{"name":"Filesystem","runner":"npx","command":"npx","args":["-y","@modelcontextprotocol/server-filesystem","."],"enabled":true}'
# mcp-server-time declares mcp>=1.23.0, and the mcp 2.0.0 SDK moved McpError out of
# mcp.shared.exceptions — an unconstrained uvx cold-resolve picks 2.0 and dies at import,
# so hold the demo seed to the 1.x line until upstream ships a 2.0-compatible release.
seed '{"name":"Time","runner":"uvx","command":"uvx","args":["--with","mcp<2","mcp-server-time"],"enabled":true}'
seed '{"name":"Sequential Thinking","runner":"npx","command":"npx","args":["-y","@modelcontextprotocol/server-sequential-thinking"],"enabled":false}'
seed '{"name":"HF.co","runner":"remote","command":"https://hf.co/mcp","args":["streamable-http"],"enabled":true}'

echo "==> Waiting for the reconciler to settle (no server left starting/stopping)"
# npx/uvx cold-start downloads can take a while; the failing ones error fast.
states=""
for _ in $(seq 1 90); do
  states="$(curl -fsS "${BASE}/api/servers" \
    | python3 -c 'import sys,json; print(" ".join(s["slug"]+"="+s["state"] for s in json.load(sys.stdin)))')"
  echo "    ${states:-<none>}"
  case " ${states} " in
    *"=starting "*|*"=stopping "*) sleep 2 ;;
    *) break ;;
  esac
done

# The README captions describe an exact mix ("4 of 5 running": Memory, Filesystem,
# Time + HF.co up, Sequential Thinking stopped). Fail loudly
# rather than let the workflow commit a dashboard that no longer matches — e.g. a
# broken package, or the settle loop timing out with a server still "starting".
expect() {
  case " ${states} " in
    *" $1=$2 "*) ;;
    *) echo "ERROR: expected ${1}=${2}, got: ${states}" >&2; exit 1 ;;
  esac
}
expect memory running
expect time running
expect filesystem running
expect sequential-thinking stopped
expect hf-co running

curl -fsS -X PUT "${BASE}/api/groups/all" -H 'content-type: application/json' \
  -d '{"members":"*"}' >/dev/null

# Real traffic through the real proxy, so the usage screens capture actual counters
# instead of an empty first-run state. Every call below is a genuine MCP call to a
# running bridge — nothing is written into the usage tables directly. Best-effort:
# a tool this package renamed upstream must not fail the screenshot job, and the
# handshakes alone still register a server as reached.
echo "==> Driving demo traffic (real MCP calls through /s/<slug>/mcp)"
pushd backend >/dev/null
MCPE_SCREENSHOT_BASE="${BASE}" uv run python - <<'PY' || echo "    (traffic step skipped)"
import anyio, os
from fastmcp import Client

BASE = os.environ["MCPE_SCREENSHOT_BASE"]
# (slug, tool, arguments, repetitions) — uneven on purpose so the charts have a shape.
PLAN = [
    ("time", "get_current_time", {"timezone": "UTC"}, 5),
    ("time", "convert_time", {"source_timezone": "UTC", "time": "12:00", "target_timezone": "Europe/Berlin"}, 2),
    ("memory", "read_graph", {}, 4),
    ("memory", "create_entities", {"entities": [{"name": "demo", "entityType": "note", "observations": ["seeded"]}]}, 1),
    ("filesystem", "list_allowed_directories", {}, 3),
]


async def main() -> None:
    for slug in ("time", "memory", "filesystem", "hf-co"):
        try:
            async with Client(f"{BASE}/s/{slug}/mcp") as client:
                await client.list_tools()
        except Exception as exc:  # a server that won't talk is not fatal here
            print(f"    {slug}: handshake failed ({exc.__class__.__name__})")
    for slug, tool, args, times in PLAN:
        done = 0
        try:
            async with Client(f"{BASE}/s/{slug}/mcp") as client:
                for _ in range(times):
                    await client.call_tool(tool, args)
                    done += 1
        except Exception as exc:
            print(f"    {slug}.{tool}: {done}/{times} ({exc.__class__.__name__})")
        else:
            print(f"    {slug}.{tool}: {done}/{times}")


anyio.run(main)
PY
popd >/dev/null

echo "==> Backend ready at ${BASE} (states: ${states})"
