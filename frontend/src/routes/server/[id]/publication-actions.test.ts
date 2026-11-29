import { mount, unmount } from 'svelte';
import { expect, it, vi } from 'vitest';
import Detail from './+page.svelte';

vi.mock('$app/state', () => ({
	page: { url: new URL('http://localhost:5173/server/shift'), params: { id: 'shift' } }
}));
vi.mock('$app/navigation', () => ({ goto: vi.fn() }));

it('offers Edit without Clone on a published Server', async () => {
	vi.stubGlobal('fetch', async (url: string) => {
		if (url === '/api/servers/shift') return Response.json({
			id: 'shift', name: 'Shift handbook', slug: 'shift', state: 'stopped',
			enabled: false, runner: 'publication', command: 'reviewed', args: [], env: {},
			auth: 'bearer', tools: [], tools_count: 0, urls: {}, transports: {}
		});
		if (url === '/api/auth/status') return Response.json({});
		return new Response(null, { status: 404 });
	});
	const target = document.createElement('div');
	const page = mount(Detail, { target });
	try {
		await vi.waitFor(() => expect(target.querySelector('a[href="/server/shift/edit"]')).toBeTruthy());
		const buttons = [...target.querySelectorAll('button')].map(b => b.textContent?.trim());
		expect(buttons).not.toContain('Clone');
	} finally {
		await unmount(page);
		vi.unstubAllGlobals();
	}
});
