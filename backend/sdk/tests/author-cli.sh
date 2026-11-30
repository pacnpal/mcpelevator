#!/usr/bin/env bash
# Drive each package from a separate temporary author's directory.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
bash "$here/workflows/install.sh" "$work"
for language in python typescript; do
  cd "$work/$language"
  if [[ $language == python ]]; then
    cli=$PWD/env/bin/mcpe-recipe
    worker=plugin.py
  else
    cli=$PWD/node_modules/.bin/mcpe-recipe
    worker=plugin.mts
  fi
  "$cli" --help > usage
  grep -q validate usage
  "$cli" init client
  "$cli" pack client/recipe.json > bundle.json
  node -e 'require("node:assert/strict").equal(require("./bundle.json").contributes[0].point, "client.recipe@1")'
  "$cli" validate client/recipe.json
  node -e 'const r = require("./client/recipe.json"); delete r.version; console.log(JSON.stringify(r))' > missing.json
  if "$cli" validate missing.json 2>error; then exit 1; fi
  grep -Fx 'version: required' error
  "$cli" init handbook --template blueprint
  "$cli" pack-blueprint handbook/manifest.json "handbook/$worker" > handbook.json
  "$cli" pack-blueprint handbook/manifest.json "handbook/$worker" | diff - handbook.json
  node -e 'require("node:assert/strict").equal(require("./handbook.json").worker.runtime, process.argv[1])' "$language"
  "$cli" test handbook.json handbook/fixture.json
  node -e 'const frames = require("./handbook/fixture.json"); frames[1].response.result.title = "Wrong"; console.log(JSON.stringify(frames))' > mismatch.json
  if "$cli" test handbook.json mismatch.json 2>error; then exit 1; fi
  grep -F 'dispatch: response differs' error
  mkdir existing
  echo "keep" > existing/notes
  (cd existing && "$cli" init && "$cli" validate recipe.json)
  grep -Fx keep existing/notes
  echo "preserve me" > client/recipe.json
  if "$cli" init client; then exit 1; fi
  grep -Fx 'preserve me' client/recipe.json
done
diff "$work/python/bundle.json" "$work/typescript/bundle.json"
