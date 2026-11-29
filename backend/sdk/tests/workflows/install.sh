#!/usr/bin/env bash
# Install the actual authoring artifacts into separate, empty author projects.
set -eu
sdk=$(cd "$(dirname "$0")/../.." && pwd)
cd "$1"
mkdir python typescript dist
export UV_CACHE_DIR="$PWD/cache" npm_config_cache="$PWD/npm-cache"
uv build --offline --wheel "$sdk" -o dist
uv venv --offline --python "${SDK_PYTHON:-$sdk/../.venv/bin/python}" python/env
uv pip install --offline --python python/env/bin/python dist/*.whl
npm pack --offline --quiet "$sdk" --pack-destination dist
(cd typescript && npm install --offline --ignore-scripts --no-audit --no-fund ../dist/*.tgz)
