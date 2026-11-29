import { mkdir, writeFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import { rolldown } from 'rolldown';

const bundle = await rolldown({
  input: fileURLToPath(new URL('view.ts', import.meta.url)),
  platform: 'browser'
});
const { output: [view] } = await bundle.generate({ format: 'iife', minify: true });
await bundle.close();

const dist = new URL('dist/', import.meta.url);
await mkdir(dist, { recursive: true });
await writeFile(new URL('view.html', dist), `<!doctype html>
<html lang="en"><meta charset="utf-8"><title>Artifact preview</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
  :root { color-scheme: light dark; font: 15px system-ui, sans-serif; }
  body { margin: 0; padding: 1rem; }
  h1 { font-size: 1.25rem; margin: 0 0 .75rem; }
  figure { margin: 0; }
  figcaption { margin-bottom: .5rem; }
  details { margin-top: 1rem; }
  details code { overflow-wrap: anywhere; }
  pre, .map { border: 1px solid GrayText; border-radius: .5rem; }
  pre { max-block-size: 18rem; overflow: auto; padding: .75rem; }
  .map {
    position: relative;
    min-height: 10rem;
    background-image: linear-gradient(to right, #80808035 1px, transparent 1px),
      linear-gradient(to bottom, #80808035 1px, transparent 1px);
    background-size: 10% 25%;
  }
  .map button {
    position: absolute;
    transform: translate(-50%, -50%);
    border: 1px solid currentColor;
    border-radius: 50%;
    inline-size: 2rem;
    block-size: 2rem;
    color: #fff;
    background: #146864;
    cursor: pointer;
  }
</style>
<main aria-live="polite">Waiting for preview…</main>
<script>${view.code.replace(/<\/script/gi, '<\\/script')}</script>
</html>
`);
