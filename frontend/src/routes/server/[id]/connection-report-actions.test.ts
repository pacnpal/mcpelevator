import { mount, unmount } from 'svelte';
import { afterEach, expect, it, vi } from 'vitest';
import { setToken } from '#lib/auth.js';
import { page as location } from '../../login/fakePage.svelte';
import Detail from './+page.svelte';

vi.mock('$app/state', async () => {
	const { page } = await import('../../login/fakePage.svelte');
	return { page: {
		get url() { return page.url; },
		get params() { return { id: page.url.pathname.split('/').pop() }; }
	} };
});
vi.mock('$app/navigation', () => ({ goto: vi.fn() }));

const route = '/s/fixture/mcp';
const endpoint = `https://gateway.example${route}`;
const report = {
	route, probe_location: 'gateway', caller_role: 'admin', route_credential: 'anonymous',
	checked_at: '2026-11-29T12:00:00Z', generation: 'fixture-run',
	configuration_fingerprint: 'fixture-config', protocol_revision: null,
	stages: [{ stage: 'route', status: 'unknown', reason: 'client_authentication_untested',
		evidence: 'The route refused the anonymous probe.', remedy: 'Check with your client.', elapsed_ms: 10 }]
};
let detail: ReturnType<typeof mount> | undefined;

afterEach(async () => {
	if (detail) await unmount(detail);
	detail = undefined;
	localStorage.clear();
	vi.restoreAllMocks();
	vi.unstubAllGlobals();
});

function showDetail(getReport: () => object = () => report) {
	location.url = new URL('http://localhost/server/fixture');
	vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
		if (url === '/api/auth/status') return Response.json({});
		if (url === '/api/servers/fixture' || url === '/api/servers/other') {
			const id = url.endsWith('/other') ? 'other' : 'fixture';
			return Response.json({
				id, name: id === 'other' ? 'Other Server' : 'Fixture', slug: id, state: 'running', enabled: true,
				runner: 'remote', command: 'https://fixture.invalid/mcp', args: [], env: {},
				auth: 'token', tools: [], tools_count: 0, urls: { mcp: endpoint }, transports: {}
			});
		}
		if (url === '/api/servers/fixture/diagnostics' && init?.method === 'POST') {
			return Response.json(getReport());
		}
		return new Response('', { status: 503 });
	}));
	const target = document.createElement('div');
	detail = mount(Detail, { target });
	return target;
}

function findButton(target: HTMLElement, label: string) {
	return vi.waitFor(() => {
		const button = [...target.querySelectorAll('button')].find(b => b.textContent?.trim() === label);
		expect(button, `button '${label}'`).toBeDefined();
		return button!;
	});
}

async function clickButton(target: HTMLElement, label: string) {
	(await findButton(target, label)).click();
}

it('labels the client credential as untested on Server detail', async () => {
	const target = showDetail();
	await clickButton(target, 'Check connection');
	await vi.waitFor(() => expect(target.textContent).toContain('Client credential: untested.'));
});

it('discloses that running the direct client check can wake an idle Server', async () => {
	const target = showDetail();
	await clickButton(target, 'Check connection');
	await findButton(target, 'Copy client check');
	const diagnosis = target.querySelector('[aria-label="Connection diagnosis"]');
	expect(diagnosis?.textContent).toContain('Running it can wake an idle Server and run its Setup script.');
});

it('copies an anonymous check for the advertised endpoint without running it', async () => {
	const writeText = vi.fn<(value: string) => Promise<void>>().mockResolvedValue(undefined);
	vi.stubGlobal('navigator', { ...navigator, clipboard: { writeText } });
	setToken('fixture-control-token-not-for-clients');
	const target = showDetail();
	await clickButton(target, 'Check connection');
	const button = await findButton(target, 'Copy client check');
	const fetcher = vi.mocked(fetch);
	const beforeCopy = fetcher.mock.calls.length;
	button.click();
	const command = writeText.mock.lastCall?.[0];
	expect(command).toContain(endpoint);
	expect(command).toContain("--header 'Mcp-Protocol-Version: 2026-07-28'");
	expect(command).toContain("--header 'Mcp-Method: server/discover'");
	const request = JSON.parse(command?.match(/--data '([^']+)'/)?.[1] ?? 'null');
	expect(request).toMatchObject({
		jsonrpc: '2.0', id: 1, method: 'server/discover', params: { _meta: {
			'io.modelcontextprotocol/protocolVersion': '2026-07-28',
			'io.modelcontextprotocol/clientCapabilities': {}
		} }
	});
	expect(command).toContain('Result:');
	expect(command).toContain('Next action:');
	expect(command).toContain('--output /dev/null');
	expect(command).not.toMatch(/fixture-control-token|authorization|cookie|mcp-session-id/i);
	expect(fetcher.mock.calls.slice(beforeCopy)).toEqual([]);
});

function captureDownload() {
	const createObjectURL = vi.fn<(blob: Blob) => string>().mockReturnValue('blob:fixture');
	vi.stubGlobal('URL', class extends URL {
		static createObjectURL = createObjectURL;
		static revokeObjectURL() {}
	});
	const download = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
	return async () => {
		expect(download).toHaveBeenCalled();
		const blob = createObjectURL.mock.lastCall![0];
		expect(blob.type).toBe('application/json');
		return new Promise<string>((resolve, reject) => {
			const reader = new FileReader();
			reader.onload = () => resolve(String(reader.result));
			reader.onerror = () => reject(reader.error);
			reader.readAsText(blob);
		});
	};
}

it('downloads the staged evidence without raw upstream error fields', async () => {
	const downloadedText = captureDownload();
	const raw = 'upstream returned a seeded-raw-secret';
	const target = showDetail(() => ({
		...report, upstream_error: raw,
		stages: [{ stage: 'discovery', status: 'fail', reason: 'discovery_failed',
			evidence: 'The route did not return a valid MCP result.', remedy: 'Inspect the activation log.',
			elapsed_ms: 10, raw_error: raw }]
	}));
	await clickButton(target, 'Check connection');
	await clickButton(target, 'Download report');
	const text = await downloadedText();
	expect(text).not.toContain('seeded-raw-secret');
	expect(JSON.parse(text)).toMatchObject({
		route, checked_at: '2026-11-29T12:00:00Z', probe_location: 'gateway', client_credential: 'untested',
		stages: [{ reason: 'discovery_failed', remedy: 'Inspect the activation log.' }]
	});
});

it('replaces the visible and downloadable result on recheck', async () => {
	const downloadedText = captureDownload();
	let generation = 'first-generation';
	const target = showDetail(() => ({ ...report, generation }));
	await clickButton(target, 'Check connection');
	await vi.waitFor(() => expect(target.textContent).toContain('first-generation'));
	generation = 'second-generation';
	await clickButton(target, 'Check connection');
	await vi.waitFor(() => expect(target.textContent).toContain('second-generation'));
	expect(target.textContent).not.toContain('first-generation');
	await clickButton(target, 'Download report');
	expect(JSON.parse(await downloadedText()).generation).toBe('second-generation');
});

it('clears the result and actions when leaving and returning to Server detail', async () => {
	const target = showDetail();
	await clickButton(target, 'Check connection');
	await findButton(target, 'Download report');
	location.url = new URL('http://localhost/server/other');
	await vi.waitFor(() => expect(target.textContent).toContain('Other Server'));
	expect(target.textContent).not.toContain('Download report');
	location.url = new URL('http://localhost/server/fixture');
	await findButton(target, 'Check connection');
	expect(target.textContent).not.toMatch(/fixture-run|Download report|Copy client check/);
});
