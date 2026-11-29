import { App } from '@modelcontextprotocol/ext-apps';
import { z } from 'zod';

const notebook = z.object({
  kind: z.literal('notebook'),
  title: z.string(),
  cell: z.string(),
  code: z.string()
});
const map = z.object({
  kind: z.literal('map'),
  title: z.string(),
  layer: z.string(),
  revision: z.number().int(),
  points: z.array(z.object({
    name: z.string(),
    longitude: z.number().min(-180).max(180),
    latitude: z.number().min(-90).max(90)
  }))
});
const artifact = z.object({ preview: z.discriminatedUnion('kind', [notebook, map]) });
const sourceMetadata = z.object({ kind: z.literal('source'), revision: z.string() });
const maxSourceChars = 32_768;

const main = document.querySelector('main')!;
const app = new App({ name: 'Artifact Preview', version: '1.0.0' });

function text<K extends keyof HTMLElementTagNameMap>(tag: K, value: string) {
  const node = document.createElement(tag);
  node.textContent = value;
  return node;
}

function plot(points: z.infer<typeof map>['points']) {
  const surface = document.createElement('div');
  surface.className = 'map';
  surface.setAttribute('role', 'group');
  surface.setAttribute('aria-label', 'Map points');
  const detail = text('p', points.length ? 'Select a point to see its coordinates.' : 'No points.');
  detail.setAttribute('aria-live', 'polite');
  const longitudes = points.map((point) => point.longitude);
  const latitudes = points.map((point) => point.latitude);
  const west = Math.min(...longitudes), east = Math.max(...longitudes);
  const south = Math.min(...latitudes), north = Math.max(...latitudes);
  for (const { name, longitude, latitude } of points) {
    const pin = text('button', '●');
    pin.type = 'button';
    pin.setAttribute('aria-label', name);
    pin.style.left = `${position(longitude, west, east)}%`;
    pin.style.top = `${100 - position(latitude, south, north)}%`;
    pin.onclick = () => { detail.textContent = `${name} (${latitude}°, ${longitude}°)`; };
    surface.append(pin);
  }
  return [surface, detail];
}

function position(value: number, min: number, max: number) {
  return max === min ? 50 : 15 + 70 * (value - min) / (max - min);
}

function nativeSource(uri: string, revision: string) {
  const details = document.createElement('details');
  const locator = text('p', `Revision ${revision}`);
  locator.append(document.createElement('br'), text('code', uri));
  details.append(text('summary', 'Native source'), locator);
  if (!app.getHostCapabilities()?.serverResources) {
    details.append(text('p', 'Read this locator through the MCP endpoint.'));
    return details;
  }

  const read = text('button', 'Read native source');
  read.type = 'button';
  const status = text('p', '');
  status.setAttribute('role', 'status');
  const output = text('pre', '');
  output.hidden = true;
  read.onclick = async () => {
    read.disabled = true;
    output.hidden = true;
    status.textContent = 'Reading native source…';
    try {
      const response = await app.readServerResource({ uri });
      const item = response.contents.find((block) => block.uri === uri);
      if (!item) throw new Error('Source unavailable');
      const native = 'text' in item
        ? item.text
        : item.blob.length <= Math.ceil(maxSourceChars / 3) * 4
          ? new TextDecoder().decode(Uint8Array.from(atob(item.blob), (byte) => byte.charCodeAt(0)))
          : null;
      if (native === null || native.length > maxSourceChars) {
        status.textContent = 'Source exceeds the display limit. Use its MCP locator.';
      } else {
        status.textContent = 'Native source retrieved.';
        output.textContent = native;
        output.hidden = false;
      }
    } catch {
      status.textContent = 'Native source unavailable.';
    } finally {
      read.disabled = false;
    }
  };
  details.append(read, status, output);
  return details;
}

function renderPreview(data: z.infer<typeof artifact>['preview']) {
  const derived = document.createElement('section');
  derived.setAttribute('aria-label', 'Derived preview');
  const figure = document.createElement('figure');
  if (data.kind === 'notebook') {
    figure.append(text('figcaption', `Cell ${data.cell}`), text('pre', data.code));
  } else {
    figure.append(text('figcaption', `Layer ${data.layer} · Revision ${data.revision}`), ...plot(data.points));
  }
  derived.append(text('h1', data.title), figure);
  return derived;
}

app.ontoolresult = ({ structuredContent, content, isError }) => {
  if (isError) {
    main.textContent = 'Preview unavailable.';
    return;
  }
  const preview = artifact.safeParse(structuredContent);
  if (preview.success) {
    main.replaceChildren(renderPreview(preview.data.preview));
  } else {
    main.replaceChildren(text('p', 'Preview unavailable.'));
    const finding = content?.find((block) => block.type === 'text');
    if (finding) main.append(text('p', finding.text.slice(0, maxSourceChars)));
  }
  for (const block of content ?? []) {
    if (block.type !== 'resource_link') continue;
    const source = sourceMetadata.safeParse(block._meta?.['mcpelevator.io/artifact']);
    if (!source.success) continue;
    main.append(nativeSource(block.uri, source.data.revision));
    break;
  }
};

void app.connect().catch(() => { main.textContent = 'Could not connect to the MCP host.'; });
