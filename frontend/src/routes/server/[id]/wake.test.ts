import { mount, unmount } from 'svelte';
import { expect, it, vi } from 'vitest';
import { page as location } from '../../login/fakePage.svelte';
import Detail from './+page.svelte';

vi.mock('$app/state', async () => {
	const { page } = await import('../../login/fakePage.svelte');
	return { page: {
		get url() { return page.url; },
		get params() { return { id: 'fixture' }; }
	} };
});
vi.mock('$app/navigation', () => ({ goto: vi.fn() }));

it('discloses Setup before the separate wake action and then shows fresh discovery', async () => {
	location.url = new URL('http://localhost/server/fixture');
	const target = document.createElement('div');
	const route = '/s/fixture/mcp';
	const diagnostics = '/api/servers/fixture/diagnostics';
	const report = {
		route, probe_location: 'gateway', caller_role: 'admin', route_credential: 'anonymous',
		checked_at: '2026-11-29T12:00:00Z'
	};
	const pendingWake = Promise.withResolvers<void>();
	const fetcher = vi.fn(async (url: string, init?: RequestInit) => {
		if (url === '/api/auth/status') return Response.json({ user: { role: 'admin' } });
		if (url === '/api/groups') return Response.json([{ name: 'team', members: '*', url: '/g/team/mcp' }]);
		if (url === '/api/servers/fixture') return Response.json({
			id: 'fixture', name: 'Wake fixture', slug: 'fixture', state: 'idle', enabled: true,
			runner: 'command', command: 'echo', setup_script: 'echo setup', args: [], env: {},
			auth: 'none', tools: [], tools_count: 0, urls: { mcp: route }, transports: {}
		});
		if (url === '/api/servers/fixture/logs') {
			return new Response('data: {"type":"info"}\n\n', {
				headers: { 'Content-Type': 'text/event-stream' }
			});
		}
		if (url === diagnostics && init?.method === 'POST') return Response.json({
			...report, can_wake: true,
			stages: [{ stage: 'activation', status: 'skipped', reason: 'server_idle',
				evidence: 'Observed Server state: idle.', remedy: null, elapsed_ms: 0 }]
		});
		if (url === diagnostics + '/wake' && init?.method === 'POST') {
			await pendingWake.promise;
			return Response.json({
				...report, generation: 'fresh-run',
				stages: [{ stage: 'discovery', status: 'pass', reason: 'tools_listed',
					evidence: '1 tool on the first page.', remedy: null, elapsed_ms: 2 }]
			});
		}
		return new Response('', { status: 503 });
	});
	vi.stubGlobal('fetch', fetcher);
	const component = mount(Detail, { target });
	const button = (label: string) =>
		[...target.querySelectorAll('button')].find((element) => element.textContent?.trim() === label);
	try {
		await vi.waitFor(() => expect(button('Check connection')).toBeDefined());
		const idleMessage = 'Idle. The next request to this server’s endpoint wakes it and may take longer to complete.';
		await vi.waitFor(() => {
			const logs = target.querySelector('[aria-label="Server logs"]');
			expect(logs?.textContent).toContain(idleMessage);
			expect(target.textContent?.split(idleMessage)).toHaveLength(3);
		});
		expect(button('Wake and recheck')).toBeUndefined();
		button('Check connection')!.click();

		await vi.waitFor(() => expect(target.textContent).toContain('server_idle'));
		const wake = button('Wake and recheck');
		expect(wake).toBeDefined();
		const disclosure = target.querySelector(`#${wake!.getAttribute('aria-describedby')}`);
		expect(disclosure?.textContent).toContain('A configured Setup script runs on every Startup attempt.');
		expect(fetcher.mock.calls.filter(([url]) => url === diagnostics + '/wake')).toHaveLength(0);

		wake!.click();
		wake!.click();
		const chooser = () => target.querySelector<HTMLSelectElement>('select[aria-label="Connection route"]');
		await vi.waitFor(() => expect(chooser()?.disabled).toBe(true));
		pendingWake.resolve();
		await vi.waitFor(() => expect(target.textContent).toContain('1 tool on the first page.'));
		expect(chooser()?.disabled).toBe(false);
		expect(button('Wake and recheck')).toBeUndefined();
		expect(fetcher.mock.calls.filter(([url]) => url === diagnostics + '/wake')).toHaveLength(1);
	} finally {
		pendingWake.resolve();
		await unmount(component);
		vi.unstubAllGlobals();
	}
});
