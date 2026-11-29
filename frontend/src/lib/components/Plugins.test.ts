import { mount, unmount } from 'svelte';
import { expect, it, vi } from 'vitest';
import Plugins from './Plugins.svelte';

it('shows the digest and grants and approves the reviewed bundle', async () => {
	const row = { namespace: 'org.example', name: 'studio', digest: 'abcd', grants: ['endpoint.url'], enabled: false };
	const writes: unknown[] = [];
	vi.stubGlobal('fetch', async (path: string, init: RequestInit) => {
		if (path.endsWith('/recovery')) return Response.json({ recovery_mode: false, packages: [] });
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

it('lets an admin inspect the affected Server and disable a missing package during recovery', async () => {
	const root = document.createElement('div');
	const writes: string[] = [];
	const report = { recovery_mode: true, packages: [{
		id: 'org.example/studio', mounted: null, approval: { digest: 'prior-digest', grants: [] },
		servers: [{ id: 'east', name: 'East lab', kind: 'publication', digest: 'prior-digest' }]
	}] };
	vi.stubGlobal('fetch', async (path: string, init?: RequestInit) => {
		if (path.endsWith('/recovery')) return Response.json(report);
		if (init?.method === 'DELETE') {
			writes.push(path);
			return new Response(null, { status: 204 });
		}
		return Response.json([]);
	});
	const component = mount(Plugins, { target: root });
	try {
		await vi.waitFor(() => expect(root.textContent).toContain('Plugin recovery mode'));
		expect(root.querySelector('a')?.getAttribute('href')).toBe('/server/east');
		expect(root.textContent).toContain('East lab');
		expect(root.textContent).toContain('prior-digest');
		Array.from(root.querySelectorAll('button')).find((button) => button.textContent?.includes('Disable'))!.click();
		await vi.waitFor(() => expect(writes).toEqual(['/api/settings/plugins/org.example/studio/approval']));
	} finally {
		await unmount(component);
		vi.unstubAllGlobals();
	}
});

it('resumes the signed-in admin’s exact staged upgrade after a normal boot', async () => {
	const root = document.createElement('div');
	const writes: unknown[] = [];
	vi.stubGlobal('fetch', async (path: string, init?: RequestInit) => {
		if (path.endsWith('/recovery')) return Response.json({
			recovery_mode: false, packages: [], staged_upgrades: writes.length ? [] : [{
				server_id: 'east', name: 'East lab', version: '2.0.0', blueprint: 'org.example/studio', preview_id: 'saved-review'
			}]
		});
		if (path.endsWith('/commit')) writes.push([path, JSON.parse(String(init?.body))]);
		return Response.json([]);
	});
	const component = mount(Plugins, { target: root });
	try {
		await vi.waitFor(() => expect(root.textContent).toContain('saved-review'));
		expect(root.textContent).toContain('East lab');
		expect(root.textContent).toContain('2.0.0');
		root.querySelector('button')!.click();
		await vi.waitFor(() => expect(writes).toEqual([['/api/blueprints/org.example/studio/commit', { preview_id: 'saved-review' }]]));
	} finally {
		await unmount(component);
		vi.unstubAllGlobals();
	}
});
