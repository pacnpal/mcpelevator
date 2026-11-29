#!/usr/bin/env bash
# Reverse the installed provider/consumer languages over a real gateway socket.
set -eu
fixture=$(cd "$(dirname "$0")" && pwd)
sdk=$(cd "$fixture/../.." && pwd)
project=$(mktemp -d)
gateway=
cleanup() {
  if [ -n "$gateway" ]; then kill "$gateway" 2>/dev/null || true; wait "$gateway" || true; fi
  rm -rf "$project"
}
trap cleanup EXIT
cd "$project"
export MCPE_DATA_DIR="$project/data" MCPE_ADMIN_TOKEN=fixture-admin MCPE_CONTROL_MCP=false MCPE_CATALOG_MIRROR=false
mkdir -p "$MCPE_DATA_DIR/plugins/org.example" dist
mount="$MCPE_DATA_DIR/plugins/org.example/handbook.json"
bash "$fixture/pack.sh" python "$project/python.json"
bash "$fixture/pack.sh" typescript "$project/typescript.json"
uv build --offline --wheel "$sdk" -o dist
export UV_CACHE_DIR="$project/cache" npm_config_cache="$project/npm"
uv venv --offline env
uv pip install --offline --python env/bin/python dist/*.whl
npm pack "$sdk" --offline --quiet --pack-destination dist
npm install --offline --ignore-scripts --no-audit --no-fund ./dist/*.tgz

PYTHONPATH="$sdk/.." "$sdk/../.venv/bin/python" "$fixture/gateway.py" "$project/origin" &
gateway=$!
for _ in {1..200}; do
  kill -0 "$gateway"
  [ -s origin ] && break
  sleep 0.05
done
origin=$(cat origin)
export MCPE_PREVIEW_TOKEN="$MCPE_ADMIN_TOKEN"
echo '{"input":{"title":"on call"}}' > input.json
for provider in python typescript; do
  cp "$provider.json" "$mount"
  env/bin/python "$fixture/approve.py" "$origin"
  if [ "$provider" = python ]; then consumer=node_modules/.bin/mcpe-recipe; else consumer=env/bin/mcpe-recipe; fi
  "$consumer" preview "$origin/api/blueprints/org.example/studio/preview" input.json > result.json
  env/bin/python -c 'import json; assert json.load(open("result.json")) == {"title":"ON CALL","tools":["search"],"resources":[],"prompts":[]}'
  echo "$provider provider passed with opposite installed SDK consumer"
done
