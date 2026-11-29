import { flushSync, mount, unmount } from 'svelte';
import { expect, it, vi } from 'vitest';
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

it('checks the selected running Server and shows the failing stage and remedy', async () => {
	location.url = new URL('http://localhost/server/fixture');
	const target = document.createElement('div');
	let pending: Promise<void> | undefined;
	let finish = () => {};
	const route = '/s/fixture/mcp';
	const fetcher = vi.fn(async (url: string, init?: RequestInit) => {
		if (url === '/api/auth/status') return Response.json({});
		if (['/api/servers/fixture', '/api/servers/other'].includes(url)) return Response.json({
			id: url.split('/').pop(), name: url.endsWith('/other') ? 'Second fixture' : 'Fixture', slug: 'fixture', state: 'running', enabled: true,
			runner: 'remote', command: 'https://fixture.invalid/mcp', args: [], env: {},
			auth: 'none', tools: [], tools_count: 0, urls: { mcp: route }, transports: {}
		});
		if (url === '/api/servers/fixture/diagnostics' && init?.method === 'POST') {
			await pending;
			return Response.json({
				route, probe_location: 'gateway', caller_role: 'admin', route_credential: 'anonymous',
				checked_at: '2026-11-29T12:00:00Z', generation: 'fixture-run',
				stages: [{ stage: 'discovery', status: 'fail', reason: 'discovery_failed',
					evidence: 'Invalid MCP result.', remedy: 'Inspect the activation log.', elapsed_ms: 10 }]
			});
		}
		return new Response('', { status: 503 });
	});
	vi.stubGlobal('fetch', fetcher);
	const component = mount(Detail, { target });
	try {
		await vi.waitFor(() => expect(target.textContent).toContain('Configuration'));
		const button = [...target.querySelectorAll('button')].find(b => b.textContent?.trim() === 'Check connection');
		expect(button).toBeDefined();
		button!.click();
		await vi.waitFor(() => {
			flushSync();
			expect(target.textContent).toContain('discovery_failed');
			expect(target.textContent).toContain('Inspect the activation log.');
		});
		pending = new Promise<void>(resolve => { finish = resolve; });
		button!.click();
		await vi.waitFor(() => expect(target.textContent).toContain('Checking…'));
		location.url = new URL('http://localhost/server/other');
		await vi.waitFor(() => expect(target.textContent).toContain('Second fixture'));
		finish();
		await new Promise(resolve => setTimeout(resolve, 0));
		flushSync();
		expect(target.textContent).not.toContain('discovery_failed');
	} finally {
		finish();
		await unmount(component);
		vi.unstubAllGlobals();
	}
});
