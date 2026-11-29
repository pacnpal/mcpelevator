import { mount, unmount } from 'svelte';
import { expect, it, vi } from 'vitest';
import Plugins from './Plugins.svelte';

it('shows the digest and grants and approves the reviewed bundle', async () => {
	const row = { namespace: 'org.example', name: 'studio', digest: 'abcd', grants: ['endpoint.url'], enabled: false };
	const writes: unknown[] = [];
	vi.stubGlobal('fetch', async (path: string, init: RequestInit) => {
		if (path === '/api/auth/status') return Response.json({ authenticated: true });
		if (path.endsWith('/approval') && init.method === 'PUT') {
			writes.push(JSON.parse(String(init.body)));
			row.enabled = true;
			return new Response(null, { status: 204 });
		}
		return Response.json([row]);
	});
	const root = document.createElement('div');
	const component = mount(Plugins, { target: root });
	try {
		await vi.waitFor(() => expect(root.textContent).toContain('abcd'));
		expect(root.textContent).toContain('endpoint.url');
		root.querySelector('button')!.click();
		await vi.waitFor(() => expect(root.textContent).toContain('Disable'));
		expect(writes).toEqual([{ digest: 'abcd', grants: ['endpoint.url'] }]);
	} finally {
		await unmount(component);
		vi.unstubAllGlobals();
	}
});
