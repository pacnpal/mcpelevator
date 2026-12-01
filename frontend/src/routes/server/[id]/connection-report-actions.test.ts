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
const observation = {
	observed_at: '2026-11-29T12:07:00Z',
	machine_ref: 'machine-1234567890abcdef',
	profile_ref: 'mcpe-0123456789abcdef0123456789abcdef'
};

let detail: ReturnType<typeof mount> | undefined;

afterEach(async () => {
	if (detail) await unmount(detail);
	detail = undefined;
	localStorage.clear();
	vi.restoreAllMocks();
	vi.unstubAllGlobals();
});

const team = { name: 'team', members: '*', url: 'https://groups.example/edge/g/team/mcp' };

function showDetail(getReport: (url: URL) => object = () => report, groupOnly = false, verify?: () => object) {
	location.url = new URL('http://localhost/server/fixture');
	vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
		if (url === '/api/auth/status') return Response.json({ user: { role: 'admin' } });
		if (url === '/api/groups') return Response.json([team]);
		if (url === '/api/servers/fixture' || url === '/api/servers/other') {
			const id = url.endsWith('/other') ? 'other' : 'fixture';
			return Response.json({
				id, name: id === 'other' ? 'Other Server' : 'Fixture', slug: id, state: 'running', enabled: true,
				runner: 'remote', command: 'https://fixture.invalid/mcp', args: [], env: {},
				auth: 'token', tools: [], tools_count: 0, urls: { mcp: groupOnly ? null : endpoint }, transports: {}
			});
		}
		const requested = new URL(url, window.location.origin);
		if (requested.pathname === '/api/servers/fixture/diagnostics' && init?.method === 'POST') {
			return Response.json(getReport(requested));
		}
		if (url === '/api/servers/fixture/account-setup/verify' && init?.method === 'POST' && verify) {
			return Response.json(verify());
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

async function checkTeam(revision: string, groupOnly = true) {
	const target = showDetail(url => ({
		...report,
		route: url.searchParams.get('group') === 'team' ? '/g/team/mcp' : route,
		protocol_revision: url.searchParams.get('protocol_revision')
	}), groupOnly);
	async function select(label: string, value: string) {
		const field = await vi.waitFor(() => {
			const select = target.querySelector<HTMLSelectElement>(`select[aria-label="${label}"]`);
			expect(select).toBeTruthy();
			return select!;
		});
		field.value = value;
		field.dispatchEvent(new Event('change', { bubbles: true }));
	}
	await select('Connection route', 'team');
	await select('MCP revision', revision);
	await clickButton(target, 'Check connection');
	await vi.waitFor(() => expect(target.textContent).toContain('/g/team/mcp'));
	return target;
}

it.each(['2026-07-28', '2025-11-25'])('exports selected group evidence for MCP %s', async revision => {
	const downloadedText = captureDownload();
	const target = await checkTeam(revision);
	await clickButton(target, 'Download report');
	expect(JSON.parse(await downloadedText())).toMatchObject({
		route: '/g/team/mcp', protocol_revision: revision,
		route_credential: 'anonymous', client_credential: 'untested'
	});
});

it.each([
	{ revision: '2026-07-28', groupOnly: false },
	{ revision: '2025-11-25', groupOnly: true }
])('copies the advertised group URL after the $revision check', async ({ revision, groupOnly }) => {
	const writeText = vi.fn<(command: string) => Promise<void>>().mockResolvedValue(undefined);
	vi.stubGlobal('navigator', { ...navigator, clipboard: { writeText } });
	setToken('fixture-control-token-not-for-clients');
	const target = await checkTeam(revision, groupOnly);
	await clickButton(target, 'Copy client check');
	const command = writeText.mock.lastCall?.[0];
	expect(command).toContain("endpoint='https://groups.example/edge/g/team/mcp'");
	expect(command).toContain("Mcp-Protocol-Version: 2026-07-28");
	expect(command).not.toMatch(/fixture-control-token|authorization|cookie|mcp-session-id/i);
});

it('shows build, MCP discovery and unchecked account independently', async () => {
	const target = showDetail(() => ({
		...report, readiness: { build: 'built', account: 'unchecked' },
		stages: [{ stage: 'discovery', status: 'pass', reason: 'tools_listed',
			evidence: '1 tool on the first page.', remedy: null, elapsed_ms: 1 }]
	}));
	await clickButton(target, 'Check connection');
	await findButton(target, 'Download report');
	expect(target.textContent).toContain('Build readiness');
	expect(target.textContent).toContain('MCP reachability');
	expect(target.textContent).toContain('Account readiness');
	expect(target.textContent).toContain('Unchecked');
	expect(target.textContent).not.toContain('Verify account');
});


it('lets the owner verify account explicitly from the connection result', async () => {
	const verify = vi.fn(() => ({ state: 'sign-in-required' }));
	const target = showDetail(() => ({
		...report, readiness: { build: 'built', account: 'unchecked' }, can_verify_account: true
	}), false, verify);
	await clickButton(target, 'Check connection');
	await findButton(target, 'Download report');
	expect(verify).not.toHaveBeenCalled();
	await clickButton(target, 'Verify account');
	await vi.waitFor(() => expect(target.textContent).toContain('Sign-in required'));
	expect(verify).toHaveBeenCalledTimes(1);
});

it('exports only the allowlisted account observation after explicit verification', async () => {
	const downloadedText = captureDownload();
	const target = showDetail(() => ({
		...report, readiness: { build: 'built', account: 'unchecked', username: 'private-owner' },
		can_verify_account: true
	}), false, () => ({
		state: 'vault-unavailable', username: 'private-owner',
		observation: { ...observation, cli: 'Raw CLI diagnostic', login_url: 'https://sign-in.invalid/private' },
		remedy: 'Raw CLI diagnostic https://sign-in.invalid/private'
	}));
	await clickButton(target, 'Check connection');
	await clickButton(target, 'Verify account');
	await vi.waitFor(() => expect(target.textContent).toContain('Credential store unavailable'));
	await clickButton(target, 'Download report');
	const text = await downloadedText();
	const exported = JSON.parse(text);
	expect(exported.checked_at).toBe('2026-11-29T12:00:00Z');
	expect(exported.readiness).toEqual({ build: 'built', account: 'vault-unavailable', observation });
	expect(text).not.toMatch(/private-owner|Raw CLI diagnostic|sign-in\.invalid/);
});

it('shows the account observation beside its own time and serving references', async () => {
	const target = showDetail(() => ({
		...report, readiness: { build: 'built', account: 'unchecked' }, can_verify_account: true
	}), false, () => ({ state: 'verified', observation }));
	await clickButton(target, 'Check connection');
	await clickButton(target, 'Verify account');
	await vi.waitFor(() => expect(target.textContent).toContain('Verified'));
	const section = target.querySelector('[aria-label="Connection diagnosis"]')!;
	expect(Array.from(section.querySelectorAll('time'), time => time.dateTime))
		.toEqual(['2026-11-29T12:00:00Z', '2026-11-29T12:07:00Z']);
	expect(section.textContent).toContain(observation.machine_ref);
	expect(section.textContent).toContain(observation.profile_ref);
});

it('retains the checked report and its actions when returning from Logs', async () => {
	const download = captureDownload();
	const target = showDetail();
	await clickButton(target,'Check connection');
	await findButton(target,'Download report');
	location.url = new URL('/server/fixture?tab=logs', location.url.href);
	await vi.waitFor(() => expect(target.querySelector('nav a[aria-current="page"]')?.textContent.trim()).toBe('Logs'));
	location.url = new URL('/server/fixture', location.url.href);
	await findButton(target,'Copy client check');
	await clickButton(target,'Download report');
	expect(JSON.parse(await download()).generation).toBe(report.generation);
	location.url = new URL('/server/other',location.url.href);
	await vi.waitFor(() => expect(target.querySelector('h1')?.textContent.trim()).toBe('Other Server'));
	expect(target.textContent).not.toContain('Download report');
});
