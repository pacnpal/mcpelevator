#!/usr/bin/env bash
# Current packed SDKs against the first blueprint/1 gateway and workflow-capable gateways, plus this working tree.
set -euo pipefail
repo=$(cd "$(dirname "$0")/../../../.." && pwd)
sdk="$repo/backend/sdk"
prior=d162e9b1a91d5d170038dc4c654e07daedd4c623
workflow=c313bc4287e3a9e17947b58663f6fa0bbc8cf657
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
mkdir -p "$work"/{dist,prior,workflow}
git -C "$repo" archive "$prior" backend | tar -x -C "$work/prior"
git -C "$repo" archive "$workflow" backend | tar -x -C "$work/workflow"
cd "$work"
export UV_CACHE_DIR="$work/cache" npm_config_cache="$work/npm-cache"
uv build --offline --wheel "$sdk" -o dist
uv venv --offline --python "${SDK_FLOOR_PYTHON:?provide Python 3.10}" env
uv pip install --offline --python env/bin/python dist/*.whl
env/bin/python -c 'import sys; assert sys.version_info[:2] == (3, 10); print(sys.version)'
npm pack --offline "$sdk" --quiet --pack-destination dist
npm install --offline --ignore-scripts --no-audit --no-fund ./dist/*.tgz
node --version
for host in "$work/prior/backend" "$work/workflow/backend" "$repo/backend"; do
  export MCPE_DATA_DIR="$work/data-$(basename "$(dirname "$host")")"
  export MCPE_CATALOG_MIRROR=false MCPE_CONTROL_MCP=false MCPE_ADMIN_TOKEN=fixture-admin
  dir="$MCPE_DATA_DIR/plugins/org.example"
  mkdir -p "$dir"
  for language in python typescript; do
    if [ "$language" = python ]; then cli=env/bin/mcpe-recipe; source=plugin.py
    else cli=node_modules/.bin/mcpe-recipe; source=plugin.mts; fi
    "$cli" pack-blueprint "$sdk/tests/blueprints/manifest.json" "$sdk/tests/blueprints/$source" > "$dir/handbook.json"
    if [ "$language" = python ] && [ "$host" = "$work/prior/backend" ]; then
      env/bin/python - "$dir/handbook.json" <<'PYTHON'
import json, subprocess, sys
from pathlib import Path
source = json.loads(Path(sys.argv[1]).read_text())["worker"]["source"]
messages = [
    {"id":"hello","method":"initialize","params":{"versions":["blueprint/1"]}},
    {"id":"preview","method":"dispatch","params":{"input":{"title":"on call"},"handles":{}}},
    {"method":"shutdown"},
]
frames = "".join(json.dumps({"jsonrpc":"2.0", **msg}) + "\n" for msg in messages)
process = subprocess.run([sys.executable, "-I", "-c", source], input=frames, text=True,
                         capture_output=True, check=True, timeout=10)
hello, plan = map(json.loads, process.stdout.splitlines())
assert hello["result"] == {"version":"blueprint/1"} and plan["result"]["title"] == "ON CALL"
print("Packed Python worker initialized, previewed and exited on Python 3.10")
PYTHON
    fi
    PYTHONPATH="$host" "$repo/backend/.venv/bin/python" "$sdk/tests/blueprints/check.py"
    echo "$language packed preview passed on $host"
  done
done
