import { flushSync, mount, unmount } from 'svelte';
import { fromStore, writable } from 'svelte/store';
import { expect, it, vi } from 'vitest';
import type { ServerSummary } from '#lib/types.js';
import CopyMenu from './CopyMenu.svelte';

it('copies an approved external recipe for a group from Add to client', async () => {
	const root = document.createElement('div');
	const config = { httpUrl: 'https://example.test/g/demo/mcp' };
	const server: ServerSummary = {
		id: 'group:demo', slug: 'demo', name: 'Demo', runner: 'remote', enabled: true,
		state: 'running', transports: { mcp_http: true, rest_openapi: false },
		auth: 'none', urls: { mcp: config.httpUrl, rest: null }, pid: null, port: null,
		last_error: null, startup_status: null, tools_count: 0
	};
	vi.stubGlobal('fetch', async (path: string) => {
		if (path === '/api/auth/status') return Response.json({ authenticated: true });
		if (path === '/api/settings/plugins/recipes?target=group%3Ademo')
			return Response.json([{ id: 'org.example/studio', config }]);
		return new Response(null, { status: 404 });
	});
	const clipboard = vi.fn();
	vi.stubGlobal('navigator', { clipboard: { writeText: clipboard } });
	const component = mount(CopyMenu, { target: root, props: { server } });
	try {
		root.querySelector('button')!.click();
		await vi.waitFor(() => expect(root.textContent).toContain('org.example/studio'));
		Array.from(root.querySelectorAll('button')).find(b => b.textContent.includes('org.example/studio'))!.click();
		await vi.waitFor(() => expect(clipboard).toHaveBeenCalledWith(JSON.stringify(config, null, 2)));
	} finally {
		await unmount(component);
		vi.unstubAllGlobals();
	}
});

it.each([
	['lab', '/s/lab/mcp'],
	['group:demo', '/g/demo/mcp']
])('updates the open menu for %s when the public URL is saved and cleared', async (id, path) => {
	const root = document.createElement('div');
	const initial = 'https://first.example' + path;
	const saved = 'https://second.example/office' + path;
	const local = 'http://localhost' + path;
	const current = fromStore(writable(initial));
	const server: ServerSummary = {
		id, name: 'Lab', slug: 'lab', runner: 'remote', enabled: true, state: 'running',
		transports: { mcp_http: true, rest_openapi: false }, auth: 'none',
		urls: { get mcp() { return current.current; }, rest: null },
		pid: null, port: null, last_error: null, startup_status: null, tools_count: 0
	};
	const recipe = (destination: string) => Response.json([{id: 'example/studio', config: { address: destination }}]);
	const pending = Promise.withResolvers<Response>();
	vi.stubGlobal('fetch', async (url: string) => {
		if (url === '/api/auth/status') return Response.json({authenticated: true});
		if (url === '/api/settings/plugins/recipes?target=' + encodeURIComponent(id))
			return current.current === saved ? pending.promise : recipe(current.current);
		return new Response(null, {status: 404});
	});
	const writeText = vi.fn();
	vi.stubGlobal('navigator', {clipboard: {writeText}});
	const component = mount(CopyMenu, {target: root, props: {server}});
	const studio = () => [...root.querySelectorAll('button')].find(b => b.textContent.includes('example/studio'));
	try {
		root.querySelector('button')!.click();
		await vi.waitFor(() => expect(studio()).toBeDefined());
		current.current = saved;
		flushSync();
		await vi.waitFor(() => expect(studio()).toBeUndefined());
		current.current = local;
		flushSync();
		await vi.waitFor(() => expect(studio()).toBeDefined());
		pending.resolve(recipe(saved));
		await pending.promise;
		await new Promise(resolve => setTimeout(resolve, 0));
		studio()!.click();
		await vi.waitFor(() => expect(writeText).toHaveBeenCalledWith(JSON.stringify({address: local}, null, 2)));
	} finally {
		await unmount(component);
		vi.unstubAllGlobals();
	}
});
