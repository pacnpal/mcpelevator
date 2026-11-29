#!/usr/bin/env bash
# Pack a self-contained blueprint using a clean, offline SDK installation.
set -eu
sdk=$(cd "$(dirname "$0")/../.." && pwd)
language=$1
out=$2
author_dir=$(mktemp -d)
trap 'rm -rf "$author_dir"' EXIT
cd "$author_dir"
mkdir dist
cp "$sdk/tests/blueprints/manifest.json" manifest.json
if [ "$language" = python ]; then
  uv build --offline --wheel "$sdk" -o dist >&2
  export UV_CACHE_DIR="$author_dir/uv-cache"
  uv venv --offline env >&2
  uv pip install --offline --python env/bin/python dist/*.whl >&2
  cp "$sdk/tests/blueprints/plugin.py" .
  env/bin/mcpe-recipe pack-blueprint manifest.json plugin.py > "$out"
else
  export npm_config_cache="$author_dir/npm-cache"
  npm pack "$sdk" --offline --quiet --pack-destination dist >&2
  npm install --offline --ignore-scripts --no-audit --no-fund ./dist/*.tgz >&2
  cp "$sdk/tests/blueprints/plugin.mts" .
  "$sdk/../../frontend/node_modules/.bin/tsc" --noEmit --strict --skipLibCheck --target esnext --module nodenext plugin.mts
  node_modules/.bin/mcpe-recipe pack-blueprint manifest.json plugin.mts > "$out"
fi
