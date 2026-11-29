import { mount, unmount } from 'svelte';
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
