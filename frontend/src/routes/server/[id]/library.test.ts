import { mount, unmount } from 'svelte';
import { expect, it, vi } from 'vitest';
import Detail from './+page.svelte';

vi.mock('$app/state', () => ({
	page: { url: new URL('http://localhost:5173/server/research'), params: { id: 'research' } }
}));
vi.mock('$app/navigation', () => ({ goto: vi.fn() }));

it('opens and cites the selected passage when two papers share a title', async () => {
	const target = document.createElement('div');
	const path = '/api/servers/research';
	const tide = 'research://papers/tides/abstract';
	vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
		if (url === '/api/auth/status') return Response.json({});
		if (url === path) return Response.json({
			id: 'research', name: 'Research library', slug: 'research', state: 'running',
			enabled: true, runner: 'command', command: 'research', args: [], env: {},
			auth: 'none', tools: [], tools_count: 0, urls: {}, transports: {}
		});
		if (url === `${path}/library`) return Response.json({
			resources: [
				{ name: 'winds', title: 'Coastal observations', uri: 'research://papers/winds/abstract' },
				{ name: 'tides', title: 'Coastal observations', uri: tide }
			], templates: [], prompts: [], unavailable: []
		});
		if (url === `${path}/library/read` && JSON.parse(String(init?.body)).uri === tide)
			return Response.json({
				uri: tide, contents: [{ text: 'Tidal measurements at dawn.', uri: tide }],
				truncated: false
			});
		return new Response(null, { status: 404 });
	});
	const copy = vi.fn().mockResolvedValue(undefined);
	Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText: copy } });
	const detail = mount(Detail, { target });
	const button = (label: string) => [...target.querySelectorAll('button')].find(
		(element) => element.textContent?.includes(label)
	);
	try {
		await vi.waitFor(() => expect(target.textContent).toContain('Configuration'));
		expect(button('Browse library')).toBeDefined();
		button('Browse library')!.click();
		await vi.waitFor(() => expect(button(tide)).toBeDefined());
		button(tide)!.click();
		await vi.waitFor(() => expect(target.textContent).toContain('Tidal measurements at dawn.'));
		button('Copy citation')!.click();
		await vi.waitFor(() => expect(copy).toHaveBeenCalledWith(
			'http://localhost:5173/server/research#resource=research%3A%2F%2Fpapers%2Ftides%2Fabstract'
		));
	} finally {
		await unmount(detail);
		Reflect.deleteProperty(navigator, 'clipboard');
		vi.unstubAllGlobals();
	}
});
