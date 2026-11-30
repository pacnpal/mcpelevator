import { flushSync, mount, unmount } from 'svelte';
import { afterEach, expect, it, vi } from 'vitest';

import ToolRunner from './ToolRunner.svelte';

let component: ReturnType<typeof mount> | undefined;

function button(label: string) {
	return [...document.querySelectorAll('button')].find((node) => node.textContent?.trim() === label);
}

function runTool() {
	component = mount(ToolRunner, {
		target: document.body,
		props: { serverId: 'notebook', tool: { name: 'compare', description: '' }, runnable: true }
	});
	flushSync();
	button('Try it')!.click();
	flushSync();
	button('Run tool')!.click();
}

afterEach(async () => {
	if (component) await unmount(component);
	component = undefined;
	document.body.replaceChildren();
	vi.unstubAllGlobals();
});

it('keeps the finding, plot and source in order and never opens a mutable chart implicitly', async () => {
	const fetchApi = vi.fn(async (url: string) => {
		if (url === '/api/auth/status') return Response.json({ required: false });
		if (url === '/api/servers/notebook/tools/compare/call') {
			return Response.json({
				is_error: false,
				structured_content: { comparison: 'A and B' },
				duration_ms: 10,
				content: [
					{ type: 'text', text: 'Run A was 2 °C warmer.' },
					{
						type: 'image',
						mime_type: 'image/png',
						data: 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jp9sAAAAASUVORK5CYII='
					},
					{
						type: 'resource_link',
						uri: 'notebook://lab/current/chart',
						name: 'Source cells',
						artifact: { kind: 'source' }
					},
					{
						type: 'resource_link',
						uri: 'notebook://lab/export/7',
						name: 'Run export',
						artifact: { kind: 'export' }
					}
				]
			});
		}
		throw new Error(`Unexpected request: ${url}`);
	});
	vi.stubGlobal('fetch', fetchApi);
	runTool();

	await vi.waitFor(() => expect(document.body.textContent).toContain('Run A was 2 °C warmer.'));
	const [finding, plot, source, exported] = [...document.querySelectorAll('pre, img, h4')].filter(
		(node) =>
			node.textContent === 'Run A was 2 °C warmer.' ||
			node instanceof HTMLImageElement ||
			node.textContent === 'Source cells' ||
			node.textContent === 'Run export'
	);
	expect([finding?.textContent, plot?.getAttribute('alt'), source?.textContent, exported?.textContent]).toEqual([
		'Run A was 2 °C warmer.',
		'Tool result',
		'Source cells',
		'Run export'
	]);
	expect(source.parentElement?.textContent).toContain('Revision unknown');
	expect(fetchApi.mock.calls.map(([url]) => url).filter((url) => url !== '/api/auth/status')).toEqual([
		'/api/servers/notebook/tools/compare/call'
	]);
});

it('shows metadata for unsupported media and rejects oversized raster previews', async () => {
	vi.stubGlobal('fetch', async (url: string) => {
		if (url === '/api/auth/status') return Response.json({ required: false });
		if (url === '/api/servers/notebook/tools/compare/call') {
			return Response.json({
				is_error: false,
				structured_content: null,
				duration_ms: 10,
				content: [
					{ type: 'image', mime_type: 'image/svg+xml', data: 'PHN2Zy8+' },
					{ type: 'image', mime_type: 'image/png', data: 'AAAA'.repeat(175_000) }
				]
			});
		}
		throw new Error(`Unexpected request: ${url}`);
	});
	runTool();

	await vi.waitFor(() => expect(document.body.textContent).toContain('Unsupported preview format: image/svg+xml'));
	expect(document.body.textContent).toContain('Image exceeds the preview limit');
	expect(document.querySelector('img, iframe, object, embed, svg image')).toBeNull();
});

it('keeps an unavailable revision separate from the current notebook', async () => {
	const requested: unknown[] = [];
	vi.stubGlobal('fetch', async (url: string, init: RequestInit) => {
		if (url === '/api/auth/status') return Response.json({ required: false });
		if (url === '/api/servers/notebook/tools/compare/call') {
			return Response.json({
				is_error: false,
				structured_content: null,
				duration_ms: 10,
				content: [{
					type: 'resource_link',
					uri: 'notebook://lab/charts/7',
					name: 'Comparison chart',
					artifact: { handle: 'exact', revision: '7', current_handle: 'current', kind: 'preview' }
				}]
			});
		}
		if (url === '/api/servers/notebook/library/read') {
			const body = JSON.parse(String(init.body));
			requested.push(body);
			if (body.handle === 'exact') return Response.json({ detail: 'resource unavailable' }, { status: 404 });
			if (body.handle === 'current') {
				return Response.json({
					uri: 'notebook://lab/current',
					contents: [{ uri: 'notebook://lab/current', mime_type: 'text/plain', text: 'Live notebook at revision 8' }],
					truncated: false
				});
			}
		}
		throw new Error(`Unexpected request: ${url}`);
	});
	runTool();

	await vi.waitFor(() => expect(button('Open revision 7')).toBeDefined());
	expect(requested).toEqual([]);
	button('Open revision 7')!.click();
	await vi.waitFor(() => expect(document.body.textContent).toContain('Revision 7 unavailable.'));
	expect(requested).toEqual([{ handle: 'exact' }]);
	expect(document.body.textContent).not.toContain('Live notebook at revision 8');

	button('Open current notebook')!.click();
	await vi.waitFor(() => expect(document.body.textContent).toContain('Live notebook at revision 8'));
	expect(document.body.textContent).toContain('Revision 7 unavailable.');
	expect(requested).toEqual([{ handle: 'exact' }, { handle: 'current' }]);
});

it('offers a bounded export as an explicit download from its resource handle', async () => {
	const createObjectURL = vi.fn(() => 'blob:export');
	const download = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
	vi.stubGlobal('URL', Object.assign(class extends URL {}, { createObjectURL, revokeObjectURL: vi.fn() }));
	vi.stubGlobal('fetch', async (url: string, init: RequestInit) => {
		if (url === '/api/auth/status') return Response.json({ required: false });
		if (url === '/api/servers/notebook/tools/compare/call') {
			return Response.json({
				is_error: false,
				structured_content: null,
				duration_ms: 10,
				content: [{
					type: 'resource_link',
					uri: 'notebook://lab/exports/7',
					name: 'Lab data',
					artifact: { handle: 'export-7', revision: '7', kind: 'export' }
				}]
			});
		}
		if (url === '/api/servers/notebook/library/read' && init.body === '{"handle":"export-7"}') {
			return Response.json({
				uri: 'notebook://lab/exports/7',
				contents: [{ uri: 'notebook://lab/exports/7', mime_type: 'text/csv', blob: 'eCx5Cg==' }],
				truncated: false
			});
		}
		throw new Error(`Unexpected request: ${url}`);
	});
	try {
		runTool();
		await vi.waitFor(() => expect(button('Open revision 7')).toBeDefined());
		button('Open revision 7')!.click();
		await vi.waitFor(() => expect(button('Download export')).toBeDefined());
		expect(createObjectURL).not.toHaveBeenCalled();
		button('Download export')!.click();
		expect(createObjectURL).toHaveBeenCalledWith(expect.objectContaining({ type: 'application/octet-stream', size: 4 }));
		expect(download.mock.contexts[0]).toMatchObject({ download: 'tool-export.csv' });
	} finally {
		download.mockRestore();
	}
});

it('opens a fresh protected cell review from the published tool result', async () => {
	const path = '/api/blueprints/procedures/notebook/revision-1/review';
	const edit = {document:'north', execution_target:'kernel-1', cell:'summary', replacement:'12 ms'};
	let submitted: unknown;
	vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
		if (url.endsWith('/call')) return Response.json({
			is_error:false, content:[], structured_content:{review_path:path, edit}, duration_ms:1
		});
		if (url === path) {
			submitted = JSON.parse(String(init?.body));
			return Response.json({status:'preview', operation_id:'pending-1'});
		}
		return Response.json({});
	});
	runTool();
	await vi.waitFor(() => expect(button('Prepare cell review')).toBeDefined());
	button('Prepare cell review')!.click();
	await vi.waitFor(() => expect(document.querySelector('a[href="/?review=pending-1"]')).toBeTruthy());
	expect(submitted).toEqual(edit);
});

it('shows both duration bars with the published units beside the finding', async () => {
	vi.stubGlobal('fetch', async (url: string) => Response.json(url === '/api/auth/status'
		? { required: false }
		: { is_error: false, structured_content: null, duration_ms: 6, content: [{
			type: 'text', text: 'North difference: 250 ms',
			meta: { 'mcpelevator.io/run-plot': { labels: ['north-a', 'north-b'], values: [450, 200], units: 'ms' } }
		}] }));
	runTool();
	await vi.waitFor(() => expect(document.querySelector('figure')?.textContent).toContain('450 ms'));
	const bars = [...document.querySelectorAll('meter')];
	expect(bars.map(bar => [bar.getAttribute('aria-label'), bar.value, bar.max])).toEqual([
		['north-a', 450, 450], ['north-b', 200, 450]
	]);
});
