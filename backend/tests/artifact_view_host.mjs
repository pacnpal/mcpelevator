// Run the published HTML in a DOM with the official MCP Apps host bridge.
import { createRequire } from 'node:module';
import { setTimeout } from 'node:timers/promises';

const frontend = createRequire(new URL('../../frontend/package.json', import.meta.url));
const author = createRequire(new URL('../sdk/examples/artifact-view/package.json', import.meta.url));
const { JSDOM, VirtualConsole } = frontend('jsdom');
const { AppBridge } = await import(author.resolve('@modelcontextprotocol/ext-apps/app-bridge'));

let input = '';
for await (const chunk of process.stdin) input += chunk;
const { html, arguments: args, result, native } = JSON.parse(input);
const host = new AppBridge(null, { name: 'Fixture host', version: '1.0.0' }, { serverResources: {} });
const reads = [];
host.onreadresource = async ({ uri }) => {
  reads.push(uri);
  if (uri !== native?.contents[0].uri) throw new Error('Source unavailable');
  return native;
};
const connected = new Promise((resolve) => { host.oninitialized = resolve; });
let window;
const transport = {
  async start() {},
  async send(data) {
    window.dispatchEvent(new window.MessageEvent('message', { data, source: window }));
  },
  async close() {}
};
await host.connect(transport);
const dom = new JSDOM(html, {
  runScripts: 'dangerously',
  pretendToBeVisual: true,
  virtualConsole: new VirtualConsole().on('jsdomError', (error) => console.error(error)),
  beforeParse(frame) {
    window = frame;
    frame.ResizeObserver = class { observe() {} disconnect() {} };
    frame.TextDecoder = TextDecoder;
    frame.postMessage = (data) => queueMicrotask(() => transport.onmessage(data));
  }
});
try {
  await Promise.race([connected, setTimeout(2000, undefined, { ref: false }).then(() => {
    throw new Error('MCP App did not initialize');
  })]);
  await host.sendToolInput({ arguments: args });
  await host.sendToolResult(result);
  await setTimeout(0);
  const document = window.document;
  const markers = document.querySelectorAll('figure button');
  markers[0]?.click();
  let retrieval = {};
  if (native) {
    const beforeClick = reads.slice();
    document.querySelector('details button')?.click();
    await setTimeout(0);
    retrieval = {
      derived: document.querySelector('section')?.getAttribute('aria-label') ?? null,
      source: document.querySelector('summary')?.textContent ?? null,
      before_click: beforeClick,
      reads,
      native: document.querySelector('details pre')?.textContent ?? null
    };
  }
  console.log(JSON.stringify({
    title: document.querySelector('h1')?.textContent ?? null,
    caption: document.querySelector('figcaption')?.textContent ?? null,
    code: document.querySelector('section pre')?.textContent ?? null,
    ...(markers.length ? {
      points: [...markers].map((marker) => marker.getAttribute('aria-label')),
      selected: document.querySelector('figure p')?.textContent
    } : {}),
    ...retrieval
  }));
} finally {
  await host.close();
  dom.window.close();
}
