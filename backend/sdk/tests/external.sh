#!/usr/bin/env bash
# Exercise the installed CLI in an author's directory outside the source tree.
set -eu
sdk=$(cd "$(dirname "$0")/.." && pwd)
project=$(mktemp -d)
trap 'rm -rf "$project"' EXIT
cd "$project"
# The offline build may need uv_build from the caller's prepared cache.
uv build --offline --wheel "$sdk" -o dist
export UV_CACHE_DIR="$project/uv-cache"
uv venv --offline author
uv pip install --offline --python author/bin/python dist/*.whl
cat > recipe.json <<'JSON'
{"namespace":"org.example","name":"studio","version":"2.3.1","kind":"client.recipe@1","urlField":"httpUrl","credentialField":"token"}
JSON
author/bin/mcpe-recipe pack recipe.json > wheel.json
echo '{"contributes":[{"credentialField":"token","id":"studio","point":"client.recipe@1","urlField":"httpUrl"}],"hostApi":"^1.0.0","id":"org.example","manifestVersion":1,"requests":["endpoint.url","credential.placeholder"],"version":"2.3.1"}' > expected.json
diff -u expected.json wheel.json
export npm_config_cache="$project/npm-cache"
npm pack "$sdk" --offline --quiet --pack-destination dist
npm install --offline --ignore-scripts --no-audit --no-fund ./dist/*.tgz
node_modules/.bin/mcpe-recipe pack recipe.json > npm.json
diff -u expected.json npm.json
for namespace in org.example net.independent; do
  author/bin/mcpe-recipe bindings "$namespace" > recipe.py
  node_modules/.bin/mcpe-recipe bindings "$namespace" > recipe.ts
  author/bin/python -c 'from recipe import ClientRecipe; from typing import get_args; import sys; assert get_args(ClientRecipe.__annotations__["namespace"]) == (sys.argv[1],)' "$namespace"
  grep -F "namespace: \"$namespace\";" recipe.ts
  author/bin/mcpe-recipe bindings "$namespace" | diff recipe.py -
  node_modules/.bin/mcpe-recipe bindings "$namespace" | diff recipe.ts -
done
cat > handoff.json <<'JSON'
{"title":"Handoff","type":"object","required":["kind","title"],"properties":{"kind":{"const":"net.independent.handoff.v1"},"title":{"type":"string"}}}
JSON
author/bin/mcpe-recipe bindings net.independent --descriptor handoff.json > handoff.py
node_modules/.bin/mcpe-recipe bindings net.independent --descriptor handoff.json > handoff.ts
author/bin/python -c 'from handoff import Handoff; from typing import get_args; assert get_args(Handoff.__annotations__["kind"]) == ("net.independent.handoff.v1",)'
grep -F 'export interface Handoff {' handoff.ts
grep -F 'kind: "net.independent.handoff.v1";' handoff.ts

cat > consumer.ts <<'TS'
import type { ClientRecipe } from './recipe';
import type { Handoff } from './handoff';
export const handoff: Handoff = {kind: 'net.independent.handoff.v1', title: 'handoff'};
export const recipe: ClientRecipe = {kind: 'client.recipe@1', name: 'studio', namespace: 'net.independent',
  version: '2.3.1', urlField: 'httpUrl', credentialField: 'token'};
TS
"$sdk/../../frontend/node_modules/.bin/tsc" --noEmit --strict --skipLibCheck consumer.ts

# Mount the actual products of the two installations under independent identities.
export MCPE_DATA_DIR="$project/host"
plugins="$MCPE_DATA_DIR/plugins"
mkdir -p "$plugins/org.example" "$plugins/net.independent"
cp wheel.json "$plugins/org.example/studio.json"
sed 's/org.example/net.independent/' recipe.json > second.json
node_modules/.bin/mcpe-recipe pack second.json > "$plugins/net.independent/studio.json"
chmod -R a-w "$plugins"
trap 'chmod -R u+w "$plugins"; rm -rf "$project"' EXIT
MCPE_CONTROL_MCP=false MCPE_CATALOG_MIRROR=false MCPE_ADMIN_TOKEN=fixture-admin \
  PYTHONPATH="$sdk/.." "$sdk/../.venv/bin/python" "$sdk/tests/host.py"
