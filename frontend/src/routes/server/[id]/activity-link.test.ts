import { mount, unmount } from 'svelte';
import { expect, it, vi } from 'vitest';
import Detail from './+page.svelte';

vi.mock('$app/state', () => ({
	page: { params: { id: 'alpha' }, url: new URL('http://localhost/server/alpha') }
}));
vi.mock('$app/navigation', () => ({ goto: vi.fn() }));

it('links to Activity filtered to the displayed server ID', async () => {
	vi.stubGlobal('fetch', async (path: string) => {
		if (path === '/api/servers/alpha') return Response.json({
			id: 'alpha', name: 'Library', slug: 'library', runner: 'remote', state: 'stopped',
			enabled: false, args: [], env: {}, urls: {}, transports: {}, tools: []
		});
		if (path === '/api/auth/status') return Response.json({});
		return new Response(null, { status: 404 });
	});
	const target = document.createElement('div');
	const detail = mount(Detail, { target });
	try {
		await vi.waitFor(() => expect(target.querySelector('h1')?.textContent).toContain('Library'));
		expect(target.querySelector('a[href="/activity?server=alpha"]')?.textContent.trim()).toBe('Activity');
	} finally {
		await unmount(detail);
		vi.unstubAllGlobals();
	}
});
