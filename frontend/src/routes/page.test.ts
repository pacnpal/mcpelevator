import { flushSync, mount, unmount } from 'svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { page } from './login/fakePage.svelte';
import type { AuthUser, ServerState, ServerSummary } from '#lib/types.js';
import Dashboard from './+page.svelte';
import RouteHarness from './groups/RouteHarness.svelte';

const nav = vi.hoisted(() => ({ goto: vi.fn(), pending: [] as (() => void)[] }));

vi.mock('$app/state', async () => ({ page: (await import('./login/fakePage.svelte')).page }));
vi.mock('$app/navigation', () => ({ goto: nav.goto, beforeNavigate: vi.fn() }));
const server = (name: string, state: ServerState): ServerSummary & {can_start: boolean} => ({
	id: name,
	slug: name,
	name,
	runner: 'npx',
	enabled: state !== 'stopped',
	can_start: state === 'stopped',
	state,
	startup_status: null,
	transports: { mcp_http: true, rest_openapi: false },
	urls: { mcp: `http://localhost/s/${name}/mcp`, rest: null },
	auth: 'none',
	last_error: null,
	pid: null,
	port: null,
	tools_count: 0,
	tool_names: [],
	owner_id: null,
	owner_name: null
});

let servers: (ServerSummary & {can_start?: boolean})[];
let user: AuthUser | null;
beforeEach(() => {
	user = null;
	servers = [server('files', 'stopped'), server('fetch', 'running')];
	vi.stubGlobal('fetch', async (url: string) => {
		if (url === '/api/servers') return Response.json(servers);
		if (url === '/api/auth/status') return Response.json({ user });
		if (url === '/api/shell/summary') return Response.json({attention: 0});
		if (url === '/api/health') return Response.json({status: 'ok'});
		if (url === '/api/usage?days=1') return Response.json({ servers: [
			{ server_id: 'files', tool_calls: 12 }, { server_id: 'fetch', tool_calls: 0 }
		] });
		if (url === '/api/usage?days=7') return Response.json({ servers: [
			{ server_id: 'files', tool_calls: 30 }, { server_id: 'fetch', tool_calls: 85 }
		] });
		throw new Error('Unexpected request ' + url);
	});
});

let dispose: (() => void) | undefined;
afterEach(() => {
	dispose?.();
	dispose = undefined;
	document.body.innerHTML = '';
	vi.unstubAllGlobals();
	nav.goto.mockReset();
	nav.pending = [];
});

async function render(url: string, withShell = user !== null) {
	page.url = new URL(url);
	const target = document.createElement('div');
	document.body.append(target);
	const component = withShell
		? mount(RouteHarness, { target, props: { Route: Dashboard } })
		: mount(Dashboard, { target });
	dispose = () => unmount(component);
	await new Promise((r) => setTimeout(r, 0));
	flushSync();
	return {
		search: () => target.querySelector<HTMLInputElement>('#server-search')!,
		chip: (label: string) =>
			[...target.querySelectorAll<HTMLButtonElement>('[aria-label="Filter by state"] button')].find(
				(b) => b.textContent?.includes(label)
			)!,
		text: () => target.textContent ?? ''
	};
}

describe('dashboard filters follow the URL', () => {
	it('clears the search text and the chips when navigation drops the query', async () => {
		const view = await render('http://localhost/?q=fil&state=stopped');
		expect(view.search().value).toBe('fil');
		expect(view.chip('Stopped').getAttribute('aria-pressed')).toBe('true');
		expect(view.text()).toContain('1 of 2 servers');

		// The home logo: same route, no query.
		page.url = new URL('http://localhost/');
		flushSync();
		expect(view.search().value).toBe('');
		expect(view.chip('Stopped').getAttribute('aria-pressed')).toBe('false');
		expect(view.text()).not.toContain('of 2 servers');
	});

	it('keeps typed text while its own navigations are in flight', async () => {
		nav.goto.mockImplementation(() => new Promise<void>((r) => nav.pending.push(r)));
		const view = await render('http://localhost/');
		const input = view.search();
		input.focus();
		input.value = 'f';
		input.dispatchEvent(new Event('input', { bubbles: true }));
		input.value = 'fe';
		input.dispatchEvent(new Event('input', { bubbles: true }));
		expect(nav.goto).toHaveBeenLastCalledWith('/?q=fe', { replace: true, reset: false });

		// The first keystroke's navigation lands after the second was typed.
		page.url = new URL('http://localhost/?q=f');
		flushSync();
		expect(input.value).toBe('fe');
		expect(document.activeElement).toBe(input);

		page.url = new URL('http://localhost/?q=fe');
		nav.pending.forEach((r) => r());
		await new Promise((r) => setTimeout(r, 0));
		flushSync();
		expect(input.value).toBe('fe');

		// With nothing of ours in flight, an outside navigation wins.
		page.url = new URL('http://localhost/?q=other');
		flushSync();
		expect(input.value).toBe('other');
	});
});

it('counts only running servers as running and terminal failures as needing attention', async () => {
	servers.push(server('sleeper', 'idle'), server('boot', 'starting'), server('broken', 'unhealthy'), server('down', 'failed'));
	const view = await render('http://localhost/');
	expect(view.text()).toContain('6 servers · 1 running · 2 need attention');
});

it('only offers filter chips with matching servers under the other filters', async () => {
	servers.push({ ...server('store', 'stopped'), runner: 'docker' });
	const view = await render('http://localhost/?state=running&runner=npx');
	expect(view.chip('Running')).toBeTruthy();
	expect(view.chip('Stopped')).toBeTruthy();
	expect(view.chip('Idle')).toBeUndefined();
	expect(view.chip('Problems')).toBeUndefined();
	const runnerGroup = document.querySelector('[aria-label="Filter by runner"]');
	expect(runnerGroup?.textContent).toContain('npx');
	expect(runnerGroup?.textContent).not.toContain('docker');
});

it('copies the advertised MCP endpoint from its server row', async () => {
	const copy = vi.fn().mockResolvedValue(undefined);
	vi.stubGlobal('navigator', { clipboard: { writeText: copy } });
	servers[0].urls.mcp = 'https://edge.example:8443/install/s/files/mcp';
	await render('http://localhost/');
	const row = document.querySelector('table[aria-label="Servers"] a[href="/server/files"]')?.closest('tr');
	expect(row?.textContent).toContain('https://edge.example:8443/install/s/files/mcp');
	row!.querySelector<HTMLButtonElement>('button[aria-label="Copy MCP URL"]')!.click();
	await vi.waitFor(() => expect(copy).toHaveBeenCalledWith('https://edge.example:8443/install/s/files/mcp'));
});

it('reports clipboard failure without claiming the endpoint was copied', async () => {
	const copy = vi.fn().mockRejectedValueOnce(new Error('clipboard unavailable')).mockResolvedValue(undefined);
	vi.stubGlobal('navigator', { clipboard: { writeText: copy } });
	const previous = Object.getOwnPropertyDescriptor(document, 'execCommand');
	const legacyCopy = vi.fn(() => false);
	Object.defineProperty(document, 'execCommand', { configurable: true, value: legacyCopy });
	try {
		await render('http://localhost/');
		const row = document.querySelector('table[aria-label="Servers"] a[href="/server/files"]')!.closest('tr')!;
		const button = row.querySelector<HTMLButtonElement>('button[aria-label="Copy MCP URL"]')!;
		button.focus();
		button.click();
		await vi.waitFor(() => expect(row.querySelector('[aria-live="polite"]')?.textContent).toContain('Could not copy MCP URL'));
		expect(legacyCopy).toHaveBeenCalledWith('copy');
		expect(row.textContent).not.toContain('MCP URL copied');
		expect(row.textContent).toContain('http://localhost/s/files/mcp');
		expect(document.querySelector('textarea')).toBeNull();
		expect(document.activeElement).toBe(button);
		button.click();
		await vi.waitFor(() => expect(row.textContent).toContain('MCP URL copied'));
	} finally {
		if (previous) Object.defineProperty(document, 'execCommand', previous);
		else Reflect.deleteProperty(document, 'execCommand');
	}
});

it('closes the client and row action menus one level at a time with Escape', async () => {
	await render('http://localhost/');
	const row = document.querySelector('table[aria-label="Servers"] a[href="/server/files"]')!.closest('tr')!;
	const actions = row.querySelector<HTMLButtonElement>('button[aria-label="Server actions"]')!;
	actions.click();
	flushSync();
	const client = [...row.querySelectorAll<HTMLButtonElement>('button')]
		.find((button) => button.textContent?.includes('Add to client'))!;
	client.click();
	flushSync();
	const panel = document.getElementById(client.getAttribute('aria-controls')!)!;
	const option = panel.querySelector('button')!;
	option.focus();
	await new Promise((resolve) => setTimeout(resolve, 0));
	const escape = (target: HTMLElement) =>
		target.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));

	escape(option);
	flushSync();
	expect(actions.getAttribute('aria-expanded')).toBe('true');
	expect(client.getAttribute('aria-expanded')).toBe('false');
	expect(document.activeElement).toBe(client);

	escape(client);
	flushSync();
	expect(actions.getAttribute('aria-expanded')).toBe('false');
	expect(document.activeElement).toBe(actions);
});

function cell(id: string, column: string) {
	const index = [...document.querySelectorAll('table[aria-label="Servers"] th')].findIndex(th => th.textContent === column);
	return document.querySelector(`table[aria-label="Servers"] a[href="/server/${id}"]`)!.closest('tr')!.cells[index];
}

it('shows tools and one-day calls while sorting by seven-day usage', async () => {
	servers[0].tools_count = 8;
	await render('http://localhost/?sort=used');
	const rows = [...document.querySelectorAll('table[aria-label="Servers"] tbody tr')];
	expect(rows.map(row => row.querySelector('a')?.textContent)).toEqual(['fetch', 'files']);
	const value = (id: string, column: string) => cell(id, column).textContent?.replace(column, '').trim();
	expect(value('fetch', 'Calls · 24h')).toBe('0');
	expect(value('files', 'Calls · 24h')).toBe('12');
	expect(value('files', 'Tools')).toBe('8');
});

it('marks only endpoints with no effective auth with an open lock and a readable label', async () => {
	servers[1].auth = 'bearer';
	servers.push({ ...server('secure', 'idle'), auth: 'oauth' });
	await render('http://localhost/');
	const auth = (id: string) => cell(id, 'Auth');
	expect(auth('files')?.textContent).toContain('No auth');
	expect(auth('files')?.querySelector('svg')).toBeTruthy();
	expect(auth('fetch')?.textContent).toContain('Bearer');
	expect(auth('fetch')?.querySelector('svg')).toBeNull();
	expect(auth('secure')?.textContent).toContain('OAuth');
});

it('names the provider and Expose restriction separately for enabled and disabled servers', async () => {
	servers = [
		{ ...server('open', 'running'), no_auth_when_exposed: true },
		{ ...server('built-in', 'running'), runner: 'mcpelevator', no_auth_when_exposed: false },
		{ ...server('disabled', 'stopped'), no_auth_when_exposed: false }
	];
	await render('http://localhost/');
	const open = cell('open', 'Auth');
	expect(open?.querySelector('svg')).toBeTruthy();
	expect(open?.textContent).toContain('No auth');
	const protectedEndpoint = cell('built-in', 'Auth');
	expect(protectedEndpoint?.textContent).toContain('No auth provider');
	expect(protectedEndpoint?.textContent).toContain('Restricted in Expose mode');
	expect(protectedEndpoint?.querySelector('svg')).toBeNull();
	expect(cell('disabled', 'Auth')?.textContent).not.toContain('Restricted in Expose mode');
});

it('shows the parked glyph and wake explanation alongside the idle state', async () => {
	servers[0].state = 'idle';
	servers[0].enabled = true;
	await render('http://localhost/');
	const state = cell('files', 'State');
	expect(state.textContent).toContain('Idle');
	expect(state.textContent).toContain('parked · wakes on the next request');
	expect(state.querySelector('svg')).toBeTruthy();
	expect(document.querySelector('table[aria-label="Servers"] a[href="/server/fetch"]')!.closest('tr')!.textContent).not.toContain('parked');
});

it('updates a stopped server to running while the operator stays on the page', async () => {
	vi.useFakeTimers();
	try {
		const mounted = render('http://localhost/');
		await vi.advanceTimersByTimeAsync(0);
		const view = await mounted;
		expect(view.text()).toContain('2 servers · 1 running');
		servers[0] = server('files', 'running');
		await vi.advanceTimersByTimeAsync(5000);
		flushSync();
		expect(view.text()).toContain('2 servers · 2 running');
		expect([...document.querySelectorAll('button')].some(button => button.textContent?.trim() === 'Refresh')).toBe(false);
	} finally {
		vi.useRealTimers();
	}
});

it('gives an empty instance one catalog action and one manual add link', async () => {
	servers = [];
	await render('http://localhost/');
	const creationLinks = [...document.querySelectorAll('a[href="/catalog"], a[href="/add"]')];
	expect(creationLinks.map(link => link.textContent?.trim())).toEqual(['Browse the catalog', 'Add manually']);
});

const admin: AuthUser = { id: 'admin', name: 'Taylor', role: 'admin', local_runners: true, linked: false };

function checkbox(name: string) {
	return document.querySelector<HTMLInputElement>(`input[aria-label="Select ${name}"]`)!;
}

function checkedServers() {
	return [...document.querySelectorAll<HTMLInputElement>('tbody input[type="checkbox"]:checked')]
		.map(input => input.getAttribute('aria-label'));
}

it('selects a range in the current visible order and drops hidden selections', async () => {
	user = admin;
	servers = [
		{ ...server('zeta', 'stopped'), tools_count: 0 },
		{ ...server('alpha', 'stopped'), tools_count: 1 },
		{ ...server('hidden', 'running'), tools_count: 9 },
		{ ...server('gamma', 'stopped'), tools_count: 4 },
		{ ...server('beta', 'stopped'), tools_count: 8 }
	];
	await render('http://localhost/?state=stopped');
	expect(checkbox('alpha')).toBeTruthy();
	checkbox('alpha').click();
	flushSync();

	page.url = new URL('http://localhost/?state=stopped&sort=tools');
	flushSync();
	checkbox('beta').dispatchEvent(new MouseEvent('click', { bubbles: true, shiftKey: true, cancelable: true }));
	flushSync();
	expect(checkedServers()).toEqual(['Select beta', 'Select gamma', 'Select alpha']);
	expect(document.querySelector('[aria-label="Server selection"]')?.textContent).toContain('3 selected');

	page.url = new URL('http://localhost/?q=alpha&state=stopped&sort=tools');
	flushSync();
	expect(checkedServers()).toEqual(['Select alpha']);
	page.url = new URL('http://localhost/?state=stopped&sort=tools');
	flushSync();
	expect(checkedServers()).toEqual(['Select alpha']);
});

function bulkButtons() {
	return [...document.querySelectorAll<HTMLButtonElement>('[aria-label="Server selection"] button')];
}

it('offers only lifecycle actions shared by every selected server', async () => {
	user = admin;
	servers = [
		server('parked', 'idle'), server('broken', 'failed'),
		server('live', 'running'), server('off', 'stopped')
	];
	await render('http://localhost/');
	const actions = () => bulkButtons().map(button => button.textContent?.trim()).filter(label => label !== 'Clear selection');

	checkbox('live').click();
	checkbox('off').click();
	flushSync();
	expect(actions()).toEqual([]);

	checkbox('off').click();
	checkbox('parked').click();
	checkbox('broken').click();
	flushSync();
	expect(actions()).toEqual(['Stop', 'Restart']);

	bulkButtons().find(button => button.textContent?.trim() === 'Clear selection')!.click();
	flushSync();
	checkbox('off').click();
	flushSync();
	expect(actions()).toEqual(['Start']);
});

it('withholds bulk Start when one selected server lacks permission or has no decision', async () => {
	user = admin;
	servers = [
		{...server('remote', 'stopped'), runner: 'remote', can_start: true},
		{...server('container', 'stopped'), runner: 'docker', can_start: false},
		{...server('unknown', 'stopped'), can_start: undefined}
	];
	await render('http://localhost/');
	const start = () => bulkButtons().find(button => button.textContent?.trim() === 'Start');
	checkbox('remote').click();
	flushSync();
	expect(start()).toBeDefined();
	for (const blocked of ['container', 'unknown']) {
		checkbox(blocked).click();
		flushSync();
		expect(start()).toBeUndefined();
		checkbox(blocked).click();
		flushSync();
		expect(start()).toBeDefined();
	}
});

it('keeps the pending batch guarded and reports failed and successful servers individually', async () => {
	user = admin;
	servers = [server('beta', 'stopped'), server('alpha', 'stopped')];
	const fetch = globalThis.fetch;
	const writes: string[] = [];
	let finishFirst!: (response: Response) => void;
	const first = new Promise<Response>(resolve => (finishFirst = resolve));
	vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
		if (init?.method !== 'POST') return fetch(url, init);
		writes.push(url);
		return url === '/api/servers/alpha/enable' ? first : Response.json(server('beta', 'running'));
	});

	await render('http://localhost/');
	checkbox('alpha').click();
	checkbox('beta').click();
	flushSync();
	const start = bulkButtons().find(button => button.textContent?.trim() === 'Start')!;
	start.click();
	await vi.waitFor(() => expect(writes).toEqual(['/api/servers/alpha/enable']));
	expect(start.disabled).toBe(true);
	expect(checkbox('alpha').disabled).toBe(true);
	const row = document.querySelector('table[aria-label="Servers"] a[href="/server/alpha"]')!.closest('tr')!;
	expect([...row.querySelectorAll('button')].find(button => button.textContent?.trim() === 'Start')?.disabled).toBe(true);
	expect(row.querySelector<HTMLButtonElement>('[aria-label="Copy MCP URL"]')?.disabled).toBe(false);
	start.click();

	finishFirst(Response.json({ detail: 'Queue occupied' }, { status: 409 }));
	await vi.waitFor(() => {
		const results = document.querySelector('[aria-label="Server action results"]');
		const items = [...(results?.querySelectorAll('li') ?? [])].map(item => item.textContent);
		expect(items).toEqual([
			expect.stringMatching(/alpha.*Failed.*Queue occupied/s),
			expect.stringMatching(/beta.*Request accepted/s)
		]);
		expect(writes).toEqual(['/api/servers/alpha/enable', '/api/servers/beta/enable']);
		const beta = document.querySelector('table[aria-label="Servers"] a[href="/server/beta"]')!.closest('tr')!;
		expect(beta.textContent).toContain('Running');
		expect(checkbox('beta').disabled).toBe(false);
	});
});

it('reconciles selection on a live role change and dispatches only to currently owned servers', async () => {
	user = admin;
	servers = [
		{ ...server('alpha', 'stopped'), owner_id: admin.id },
		{ ...server('beta', 'stopped'), owner_id: 'teammate' }
	];
	const fetch = globalThis.fetch;
	const writes: string[] = [];
	let finishFirst!: (response: Response) => void;
	const first = new Promise<Response>(resolve => (finishFirst = resolve));
	vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
		if (url === '/api/shell/summary') return Response.json({ off_host_allowed: false, attention: 0, no_auth: 0 });
		if (url === '/api/health') return Response.json({ status: 'ok', version: 'dev' });
		if (init?.method !== 'POST') return fetch(url, init);
		writes.push(url);
		return writes.length === 1
			? first
			: Response.json({ ...server('alpha', 'running'), owner_id: admin.id });
	});

	await render('http://localhost/', true);
	await vi.waitFor(() => expect(checkbox('beta')).toBeTruthy());
	checkbox('alpha').click();
	checkbox('beta').click();
	flushSync();
	const start = () => bulkButtons().find(button => button.textContent?.trim() === 'Start')!;
	start().click();
	await vi.waitFor(() => expect(writes).toEqual(['/api/servers/alpha/enable']));

	user = { ...admin, role: 'member' };
	page.url = new URL('http://localhost/?sort=tools');
	flushSync();
	await vi.waitFor(() => {
		expect(checkbox('beta')).toBeNull();
		expect(checkbox('alpha').checked).toBe(false);
		expect(document.querySelector('[aria-label="Server action results"]')).toBeNull();
	});
	finishFirst(Response.json({ ...server('alpha', 'running'), owner_id: admin.id }));
	await vi.waitFor(() => expect(checkbox('alpha').disabled).toBe(false));
	expect(writes).toEqual(['/api/servers/alpha/enable']);

	checkbox('alpha').click();
	flushSync();
	start().click();
	await vi.waitFor(() => {
		expect(writes).toEqual(['/api/servers/alpha/enable', '/api/servers/alpha/enable']);
		expect(document.querySelector('[aria-label="Server action results"]')?.textContent).toContain('Request accepted');
	});
});

it('waits for a fresh list decision after a row Stop before offering bulk Start', async () => {
	user = admin;
	servers = [server('alpha', 'running')];
	const fetch = globalThis.fetch;
	vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
		if (url !== '/api/servers/alpha/disable') return fetch(url, init);
		servers = [server('alpha', 'stopped')];
		const {can_start, ...summary} = servers[0];
		return Response.json(summary);
	});
	vi.useFakeTimers();
	try {
		const ready = render('http://localhost/');
		await vi.advanceTimersByTimeAsync(0);
		await ready;
		checkbox('alpha').click();
		const row = checkbox('alpha').closest('tr')!;
		const stop = [...row.querySelectorAll('button')].find(button => button.textContent.trim() === 'Stop')!;
		stop.click();
		await vi.advanceTimersByTimeAsync(0);
		const start = () => bulkButtons().find(button => button.textContent.trim() === 'Start');
		expect(row.textContent).toContain('Stopped');
		expect(start()).toBeUndefined();
		await vi.advanceTimersByTimeAsync(5000);
		expect(start()).toBeDefined();
	} finally {
		vi.useRealTimers();
	}
});

it('skips a queued Start when a poll withdraws that server’s permission', async () => {
	user = admin;
	servers = [server('alpha', 'stopped'), server('beta', 'stopped')];
	const first = Promise.withResolvers<Response>();
	const fetch = globalThis.fetch;
	const writes: string[] = [];
	vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
		if (init?.method !== 'POST') return fetch(url, init);
		writes.push(url);
		return url.endsWith('/alpha/enable') ? first.promise : Response.json(server('beta', 'running'));
	});
	vi.useFakeTimers();
	try {
		const ready = render('http://localhost/');
		await vi.advanceTimersByTimeAsync(0);
		await ready;
		checkbox('alpha').click();
		checkbox('beta').click();
		flushSync();
		bulkButtons().find(button => button.textContent?.trim() === 'Start')!.click();
		await vi.advanceTimersByTimeAsync(0);
		expect(writes).toEqual(['/api/servers/alpha/enable']);
		servers[1] = {...servers[1], can_start: false};
		await vi.advanceTimersByTimeAsync(5000);
		first.resolve(Response.json(server('alpha', 'running')));
		await vi.advanceTimersByTimeAsync(0);
		expect(writes).toEqual(['/api/servers/alpha/enable']);
		expect(document.querySelector('[aria-label="Server action results"]')?.textContent)
			.toMatch(/beta.*Skipped/s);
	} finally {
		vi.useRealTimers();
	}
});

it('skips a queued row if filtering removed its selection before it returned', async () => {
	user = admin;
	servers = [server('alpha', 'stopped'), server('beta', 'stopped')];
	const fetch = globalThis.fetch;
	const writes: string[] = [];
	let finishFirst!: (response: Response) => void;
	const first = new Promise<Response>(resolve => (finishFirst = resolve));
	vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
		if (init?.method !== 'POST') return fetch(url, init);
		writes.push(url);
		return url === '/api/servers/alpha/enable' ? first : Response.json(server('beta', 'running'));
	});
	await render('http://localhost/');
	checkbox('alpha').click();
	checkbox('beta').click();
	flushSync();
	bulkButtons().find(button => button.textContent?.trim() === 'Start')!.click();
	await vi.waitFor(() => expect(writes).toEqual(['/api/servers/alpha/enable']));

	page.url = new URL('http://localhost/?q=alpha');
	flushSync();
	expect(checkbox('beta')).toBeNull();
	page.url = new URL('http://localhost/');
	flushSync();
	expect(checkbox('beta').checked).toBe(false);
	finishFirst(Response.json(server('alpha', 'running')));

	await vi.waitFor(() => {
		const results = document.querySelector('[aria-label="Server action results"]');
		expect(results?.textContent).toContain('All requests processed.');
		expect(writes).toEqual(['/api/servers/alpha/enable']);
		expect([...results!.querySelectorAll('li')].map(item => item.textContent)).toEqual([
			expect.stringMatching(/alpha.*Request accepted/s),
			expect.stringMatching(/beta.*Skipped.*Selection changed/s)
		]);
	});
});

it.each(['Restart', 'Stop', 'Delete'] as const)('skips a server with an individual %s pending and restarts the other selected row', async (action) => {
	user = admin;
	servers = [server('alpha', 'running'), server('beta', 'running')];
	const fetch = globalThis.fetch;
	const writes: string[] = [];
	let finishFirst!: (response: Response) => void;
	const first = new Promise<Response>(resolve => (finishFirst = resolve));
	const alphaRequest = '/api/servers/alpha' + { Restart: '/restart', Stop: '/disable', Delete: '' }[action];
	vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
		if (init?.method !== 'POST' && init?.method !== 'DELETE') return fetch(url, init);
		writes.push(url);
		return writes.length === 1 ? first : Response.json(server('beta', 'running'));
	});
	await render('http://localhost/');
	const row = document.querySelector('table[aria-label="Servers"] a[href="/server/alpha"]')!.closest('tr')!;
	if (action !== 'Stop') {
		row.querySelector<HTMLButtonElement>('[aria-label="Server actions"]')!.click();
		flushSync();
	}
	const rowButton = () => [...row.querySelectorAll('button')].find(button => button.textContent?.trim() === action)!;
	rowButton().click();
	if (action === 'Delete') {
		flushSync();
		expect(row.textContent).toContain('This stops');
		rowButton().click();
	}
	await vi.waitFor(() => expect(writes).toEqual([alphaRequest]));

	checkbox('alpha').click();
	checkbox('beta').click();
	flushSync();
	bulkButtons().find(button => button.textContent?.trim() === 'Restart')!.click();

	await vi.waitFor(() => {
		expect(writes).toEqual([alphaRequest, '/api/servers/beta/restart']);
		const report = document.querySelector('[aria-label="Server action results"]');
		expect([...report!.querySelectorAll('li')].map(item => item.textContent)).toEqual([
			expect.stringMatching(/alpha.*Skipped.*already in progress/s),
			expect.stringMatching(/beta.*Request accepted/s)
		]);
	});
	if (action === 'Delete') {
		finishFirst(new Response(null, { status: 204 }));
		await vi.waitFor(() => expect(row.isConnected).toBe(false));
	} else {
		finishFirst(Response.json(server('alpha', action === 'Stop' ? 'stopped' : 'running')));
		const label = action === 'Stop' ? 'Start' : 'Stop';
		await vi.waitFor(() => {
			const primary = [...row.querySelectorAll('button')].find(button => button.textContent?.trim() === label);
			expect(primary?.disabled).toBe(false);
		});
	}
});

it('keeps a queued table restart from being submitted again through command search', async () => {
	user = admin;
	servers = [server('alpha', 'running'), server('beta', 'running')];
	const first = Promise.withResolvers<Response>();
	const fetch = globalThis.fetch;
	const writes: string[] = [];
	vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
		if (url === '/api/groups') return Response.json([]);
		if (init?.method !== 'POST') return fetch(url, init);
		writes.push(url);
		return url.endsWith('/alpha/restart') ? first.promise : Response.json(server('beta', 'running'));
	});
	await render('http://localhost/');
	checkbox('alpha').click();
	checkbox('beta').click();
	flushSync();
	bulkButtons().find(button => button.textContent.trim() === 'Restart')!.click();
	document.querySelector<HTMLButtonElement>('[aria-label="Jump to page"]')!.click();
	const search = document.querySelector<HTMLInputElement>('dialog[open] [role="combobox"]')!;
	search.value = 'Restart beta';
	search.dispatchEvent(new Event('input', {bubbles: true}));
	const option = () => document.querySelector<HTMLButtonElement>('dialog[open] [role="option"]');
	await vi.waitFor(() => expect(option()?.textContent).toContain('Restart beta'));
	option()!.click();
	flushSync();
	const confirm = [...document.querySelectorAll<HTMLButtonElement>('dialog[open] button')]
		.find(button => button.textContent.trim() === 'Restart')!;
	confirm.click();
	await new Promise(resolve => setTimeout(resolve, 0));
	expect(writes).toEqual(['/api/servers/alpha/restart']);
	expect(confirm.disabled).toBe(true);
	first.resolve(Response.json(server('alpha', 'running')));
	await vi.waitFor(() => expect(confirm.disabled).toBe(false));
	expect(writes).toEqual(['/api/servers/alpha/restart', '/api/servers/beta/restart']);
});

it('keeps Clone and a batch from starting while the other owns navigation', async () => {
	user = admin;
	servers = [server('alpha', 'running'), server('beta', 'running')];
	const first = Promise.withResolvers<Response>(), cloned = Promise.withResolvers<Response>();
	const writes: string[] = [];
	const fetch = globalThis.fetch;
	vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
		if (init?.method !== 'POST') return fetch(url, init);
		writes.push(url);
		return url.endsWith('/clone') ? cloned.promise : first.promise;
	});
	await render('http://localhost/');
	checkbox('alpha').click();
	flushSync();
	const restart = bulkButtons().find(button => button.textContent.trim() === 'Restart')!;
	restart.click();
	const row = checkbox('beta').closest('tr')!;
	row.querySelector<HTMLButtonElement>('[aria-label="Server actions"]')!.click();
	flushSync();
	const clone = [...row.querySelectorAll('button')].find(button => button.textContent.trim() === 'Clone')!;
	clone.click();
	await new Promise(resolve => setTimeout(resolve, 0));
	expect(writes).toEqual(['/api/servers/alpha/restart']);
	expect(clone.disabled).toBe(true);
	first.resolve(Response.json(server('alpha', 'running')));
	await vi.waitFor(() => expect(clone.disabled).toBe(false));
	clone.click();
	await vi.waitFor(() => expect(writes).toContain('/api/servers/beta/clone'));
	expect(restart.disabled).toBe(true);
	page.url = new URL('http://localhost/?q=alpha');
	flushSync();
	expect(checkbox('beta')).toBeNull();
	page.url = new URL('http://localhost/');
	flushSync();
	const restored = checkbox('beta').closest('tr')!;
	restored.querySelector<HTMLButtonElement>('[aria-label="Server actions"]')!.click();
	flushSync();
	const cloneAgain = [...restored.querySelectorAll('button')].find(button => button.textContent.trim() === 'Clone')!;
	cloneAgain.click();
	await new Promise(resolve => setTimeout(resolve, 0));
	expect(writes.filter(url => url.endsWith('/clone'))).toHaveLength(1);
	expect(cloneAgain.disabled).toBe(true);
	cloned.resolve(Response.json(server('copy', 'stopped')));
	await vi.waitFor(() => expect(nav.goto).toHaveBeenCalledWith('/server/copy'));
	await vi.waitFor(() => expect(restart.disabled).toBe(false));
});

it('disables single actions on a queued target while leaving other rows usable', async () => {
	user = admin;
	servers = [server('alpha', 'running'), server('beta', 'running'), server('gamma', 'running')];
	const fetch = globalThis.fetch;
	let finishFirst!: (response: Response) => void;
	const first = new Promise<Response>(resolve => (finishFirst = resolve));
	vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
		if (init?.method !== 'POST') return fetch(url, init);
		return url === '/api/servers/alpha/restart' ? first : Response.json(server('beta', 'running'));
	});

	await render('http://localhost/');
	checkbox('alpha').click();
	checkbox('beta').click();
	flushSync();
	bulkButtons().find(button => button.textContent?.trim() === 'Restart')!.click();
	flushSync();
	const row = (id: string) => document.querySelector(`table[aria-label="Servers"] a[href="/server/${id}"]`)!.closest('tr')!;
	const action = (id: string, label: string) =>
		[...row(id).querySelectorAll('button')].find(button => button.textContent?.trim() === label);
	row('beta').querySelector<HTMLButtonElement>('[aria-label="Server actions"]')!.click();
	flushSync();

	expect(action('beta', 'Stop')?.disabled).toBe(true);
	expect(action('beta', 'Restart')?.disabled).toBe(true);
	expect(action('beta', 'Delete')?.disabled).toBe(true);
	expect(action('gamma', 'Stop')?.disabled).toBe(false);
	finishFirst(Response.json(server('alpha', 'running')));
	await vi.waitFor(() => expect(action('beta', 'Delete')?.disabled).toBe(false));
});
