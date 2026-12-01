import { mount, tick, unmount } from 'svelte';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { SLOW_POLL_MS } from '#lib/startup.js';
import type { GroupInfo, ServerSummary } from '#lib/types.js';
import Route from './+page.svelte';
import RouteHarness from './RouteHarness.svelte';

vi.mock('$app/state', () => ({ page: { url: new URL('http://localhost/groups') } }));
vi.mock('$app/navigation', () => ({ goto: vi.fn() }));

const endpoint = 'https://mcp.example.test/g/research/mcp';
const group: GroupInfo = { name: 'research', members: ['s-docs', 's-search'], url: endpoint };
const servers = [
	{ id: 's-search', slug: 'search', name: 'Search', state: 'running' },
	{ id: 's-docs', slug: 'docs', name: 'Docs', state: 'unhealthy' },
	{ id: 's-time', slug: 'time', name: 'Time', state: 'stopped' }
] as const;
const summaries = servers.map((server): ServerSummary => ({
	...server,
	runner: 'remote',
	enabled: server.state !== 'stopped',
	startup_status: null,
	transports: { mcp_http: true, rest_openapi: false },
	urls: { mcp: null, rest: null },
	auth: 'none',
	last_error: null,
	pid: null,
	port: null,
	tools_count: 0
}));

let app: ReturnType<typeof mount> | undefined;

function render(role: 'admin' | 'member' = 'admin', publicUrl = () => endpoint,
	readGroups?: () => Response | Promise<Response> | undefined) {
	let groups = [group];
	const groupPath = '/api/groups/research';
	const responses: Record<string, unknown> = {
		'/api/auth/status': { enforced: true, authenticated: true, user: { role, name: 'Taylor' } },
		'/api/health': { status: 'ok', version: 'dev' },
		'/api/settings': { default_auth_provider: 'none' },
		'/api/servers': summaries
	};
	const fetch = vi.fn(async (url: string, init?: RequestInit) => {
		if (url === '/api/shell/summary') {
			return Response.json({
				off_host_allowed: false, attention: 1, no_auth: 0,
				...(role === 'admin' ? { group_count: groups.length } : {})
			});
		}
		if (url === '/api/groups') return readGroups?.() ?? Response.json(groups.map(row => ({...row, url: publicUrl()})));
		if (url === '/api/settings/plugins/recipes?target=group%3Aresearch')
			return Response.json([{id: 'example/studio', config: {transportUrl: publicUrl()}}]);
		if (url === groupPath + '/restart' && init?.method === 'POST') {
			return Response.json({ name: 'research', restarted: ['s-search'], skipped: [], failed: [] });
		}
		if (url === groupPath && init?.method === 'PUT') {
			const updated = { ...group, ...JSON.parse(String(init.body)) };
			groups = [updated];
			return Response.json(updated);
		}
		if (url === groupPath && init?.method === 'DELETE') {
			groups = [];
			return new Response(null, { status: 204 });
		}
		return url in responses ? Response.json(responses[url]) : new Response(null, { status: 404 });
	});
	vi.stubGlobal('fetch', fetch);
	app = mount(RouteHarness, { target: document.body, props: { Route } });
	return fetch;
}

function clickButton(name: string) {
	const button = Array.from(document.querySelectorAll<HTMLButtonElement>('main button')).find(
		(button) => (button.getAttribute('aria-label') ?? button.textContent?.trim()) === name
	);
	expect(button, name).toBeDefined();
	button!.click();
}

const scrollIntoView = HTMLElement.prototype.scrollIntoView;
beforeEach(() => {
	HTMLElement.prototype.scrollIntoView = () => {};
});

afterEach(async () => {
	if (app) await unmount(app);
	app = undefined;
	document.body.replaceChildren();
	vi.unstubAllGlobals();
	vi.useRealTimers();
	HTMLElement.prototype.scrollIntoView = scrollIntoView;
});

it('shows the running member count and copies the configured group endpoint', async () => {
	const writeText = vi.fn();
	vi.stubGlobal('navigator', { clipboard: { writeText } });
	render();
	const main = document.querySelector('main')!;
	await vi.waitFor(() => expect(main.textContent).toContain('1 running'));
	expect(main.textContent).toContain(endpoint);
	clickButton('Copy research MCP URL');
	expect(writeText).toHaveBeenCalledWith(endpoint);
});

it('refreshes the displayed group URL and its open plugin menu after a Network change', async () => {
	vi.useFakeTimers({toFake: ['setTimeout', 'clearTimeout']});
	const writeText = vi.fn();
	vi.stubGlobal('navigator', {clipboard: {writeText}});
	let current = endpoint;
	try {
		render('admin', () => current);
		await vi.waitFor(() => expect(document.querySelector('main')?.textContent).toContain(endpoint));
		clickButton('Add to client');
		const studio = () => [...document.querySelectorAll<HTMLButtonElement>('main button')].find(b => b.textContent.includes('example/studio'));
		await vi.waitFor(() => expect(studio()).toBeDefined());
		current = 'http://localhost/g/research/mcp';
		await vi.advanceTimersByTimeAsync(SLOW_POLL_MS);
		await vi.waitFor(() => expect(document.querySelector('main')?.textContent).toContain(current));
		await vi.waitFor(() => expect(studio()).toBeDefined());
		studio()!.click();
		await vi.waitFor(() => expect(writeText).toHaveBeenCalledWith(JSON.stringify({transportUrl: current}, null, 2)));
	} finally {
		vi.useRealTimers();
	}
});

async function renderWithPendingGroupPoll() {
	vi.useFakeTimers({toFake: ['setTimeout', 'clearTimeout']});
	const pending = Promise.withResolvers<Response>();
	const read = vi.fn<() => Response | Promise<Response> | undefined>();
	const fetch = render('admin', undefined, read);
	await vi.waitFor(() => expect(document.querySelector('main')!.textContent).toContain(endpoint));
	read.mockClear();
	read.mockReturnValueOnce(pending.promise);
	await vi.advanceTimersByTimeAsync(SLOW_POLL_MS);
	async function finishPoll(rows = [group]) {
		pending.resolve(Response.json(rows));
		await vi.advanceTimersByTimeAsync(0);
	}
	return {fetch, read, finishPoll};
}

it('shows a slow group response across multiple polling intervals and retries after an error', async () => {
	const {read, finishPoll} = await renderWithPendingGroupPoll();
	const main = document.querySelector('main')!;
	const updated = 'https://next.example/g/research/mcp';
	const cleared = 'http://localhost/g/research/mcp';
	await vi.advanceTimersByTimeAsync(2 * SLOW_POLL_MS);
	await finishPoll([{...group, url: updated}]);
	expect(main.textContent).toContain(updated);
	expect(read).toHaveBeenCalledTimes(1);

	read.mockResolvedValueOnce(new Response(null, {status: 503}));
	await vi.advanceTimersByTimeAsync(SLOW_POLL_MS);
	expect(main.textContent).toContain(updated);
	read.mockResolvedValueOnce(Response.json([{...group, url: cleared}]));
	await vi.advanceTimersByTimeAsync(SLOW_POLL_MS);
	expect(main.textContent).toContain(cleared);
});

it('replaces the ordered group members only after confirmation', async () => {
	const {fetch, finishPoll} = await renderWithPendingGroupPoll();
	const writes = () => fetch.mock.calls.filter(([, init]) => init?.method === 'PUT');

	clickButton('Edit group research');
	await tick();
	const time = Array.from(document.querySelectorAll('form label')).find((label) => label.textContent?.includes('Time'));
	time!.querySelector('input')!.click();
	await tick();

	clickButton('Update group');
	await tick();
	clickButton('Cancel');
	await tick();
	expect(writes()).toEqual([]);

	clickButton('Update group');
	await tick();
	expect(writes()).toEqual([]);
	clickButton('Replace members');
	await vi.waitFor(() => {
		expect(writes()).toEqual([['/api/groups/research', expect.objectContaining({
			body: '{"members":["s-docs","s-search","s-time"]}'
		})]]);
		expect(document.querySelector('main')!.textContent).toContain('3 servers');
	});
	await finishPoll();
	expect(document.querySelector('main')!.textContent).toContain('3 servers');
});

it('deletes a group only after confirmation and updates the navigation count', async () => {
	const {fetch, finishPoll} = await renderWithPendingGroupPoll();
	const writes = () => fetch.mock.calls.filter(([, init]) => init?.method === 'DELETE');

	clickButton('Delete group research');
	await vi.waitFor(() => expect(document.querySelector('main')!.textContent).toContain('revokes tokens'));
	clickButton('Cancel');
	await tick();
	expect(writes()).toEqual([]);

	clickButton('Delete group research');
	await tick();
	expect(writes()).toEqual([]);
	clickButton('Delete');
	await vi.waitFor(() => {
		expect(writes()).toEqual([['/api/groups/research', expect.anything()]]);
		expect(document.querySelector('main')!.textContent).toContain('No groups yet');
		expect(document.querySelector('nav a[href="/groups"]')!.textContent?.trim()).toMatch(/Groups\s+0/);
	});
	await finishPoll();
	expect(document.querySelector('main')!.textContent).toContain('No groups yet');
});

it('restricts a member deep link before requesting privileged group data', async () => {
	const fetch = render('member');
	await vi.waitFor(() => expect(document.querySelector('main')!.textContent).toContain('Only admins'));
	expect(document.querySelector('nav a[href="/groups"]')).toBeNull();
	expect(document.querySelector('main form')).toBeNull();
	const requests = fetch.mock.calls.map(([url]) => url);
	expect(requests).not.toContain('/api/groups');
	expect(requests).not.toContain('/api/settings');
});

it('restarts the enabled group members and reports the result', async () => {
	const fetch = render();
	const restarts = () => fetch.mock.calls.filter(([url]) => url === '/api/groups/research/restart');
	await vi.waitFor(() => expect(document.querySelector('main')!.textContent).toContain(endpoint));

	clickButton('Restart');
	await vi.waitFor(() => {
		expect(restarts()).toEqual([['/api/groups/research/restart', expect.objectContaining({ method: 'POST' })]]);
		expect(document.body.textContent).toContain('Restarting 1 member of research.');
	});
});
