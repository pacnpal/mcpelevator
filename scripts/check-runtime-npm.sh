#!/bin/sh
# Exercise npm's bundled tar with a local package, including the executable npx runs.
set -eu

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cd "$work"
export npm_config_cache="$work/cache" npm_config_offline=true npm_config_audit=false npm_config_fund=false

mkdir package consumer
echo '{"name":"runtime-check","version":"1.0.0","bin":"cli.js"}' > package/package.json
printf '#!/usr/bin/env node\nconsole.log("runtime-check-ok")\n' > package/cli.js
(cd package && npm pack --json --pack-destination "$work") > contents.json
node -e '
  const { files, entryCount } = require("./contents.json")[0]
  const assert = require("node:assert/strict")
  assert.equal(entryCount, 2)
  assert.ok(files.some(file => file.path === "cli.js" && (file.mode & 0o111) === 0o111))
'

# An uncompressed tar can end before pacote finishes hashing and caching the input.
gzip -dc runtime-check-1.0.0.tgz > package.tar
node --input-type=module - "$(npm root -g)/npm/package.json" <<'JS'
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
const pacote = createRequire(process.argv[2])('pacote')
const hash = createHash('sha512').update(readFileSync('package.tar')).digest('base64')
const result = await pacote.extract('./package.tar', 'unpacked', { cache: 'tar-cache' })
assert.equal(result.integrity, `sha512-${hash}`)
JS

cd consumer
echo '{"name":"consumer","version":"1.0.0","private":true}' > package.json
npm install ../runtime-check-1.0.0.tgz
test "$(npx -- runtime-check)" = runtime-check-ok
