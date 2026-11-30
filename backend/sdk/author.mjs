import { spawnSync } from 'node:child_process';
import { constants, copyFileSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { isDeepStrictEqual } from 'node:util';

export function scaffold(directory, template) {
  const names = template === 'recipe' ? ['recipe.json'] : ['manifest.json', 'plugin.mts', 'fixture.json'];
  const base = new URL('./mcpe_recipe/starters/' + template + '/', import.meta.url);
  mkdirSync(directory, {recursive: true});
  const created = [];
  try {
    for (const name of names) {
      const dest = join(directory, name);
      copyFileSync(new URL(name, base), dest, constants.COPYFILE_EXCL);
      created.push(dest);
    }
  } catch (error) {
    for (const file of created) rmSync(file, {force: true});
    throw error;
  }
}

export function runFixture(bundle, fixture) {
  const { worker } = JSON.parse(readFileSync(bundle, 'utf8'));
  if (worker?.runtime !== 'typescript') throw Error('Expected a packed TypeScript worker');
  const cases = JSON.parse(readFileSync(fixture, 'utf8'));
  if (!Array.isArray(cases) || !cases.length) throw Error('Expected at least one request/response pair');
  const input = cases.map(test => JSON.stringify(test.request)).join('\n') + '\n';
  const directory = mkdtempSync(join(tmpdir(), 'mcpe-recipe-'));
  try {
    const source = join(directory, 'plugin.mts');
    writeFileSync(source, worker.source);
    const run = spawnSync(process.execPath, [source], {
      cwd: directory, env: {}, input, encoding: 'utf8', timeout: 15000, killSignal: 'SIGKILL'
    });
    if (run.error) throw run.error;
    if (run.status !== 0) throw Error('Worker failed: ' + (run.stderr || run.signal || String(run.status)).slice(-2048));
    const lines = run.stdout.trimEnd().split('\n').filter(Boolean);
    if (lines.length !== cases.length) throw Error(`Expected ${cases.length} responses, received ${lines.length}`);
    cases.forEach(({request, response}, i) => {
      if (!isDeepStrictEqual(JSON.parse(lines[i]), response)) throw Error(request.method + ': response differs from fixture');
    });
  } finally {
    rmSync(directory, {recursive: true, force: true});
  }
}
