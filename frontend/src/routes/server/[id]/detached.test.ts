import { mount, unmount } from 'svelte';
import { expect, it, vi } from 'vitest';
import Detail from './+page.svelte';

vi.mock('$app/state', () => ({
	page: { url: new URL('http://localhost:5173/server/lab'), params: { id: 'lab' } }
}));
vi.mock('$app/navigation', () => ({ goto: vi.fn() }));

it('downloads the detached definition from the Server detail page', async () => {
	const definition = { version: 1, name: 'Lab', launch: { runner: 'remote', required_env: ['Authorization'] } };
	vi.stubGlobal('fetch', async (url: string) => {
		if (url === '/api/servers/lab') return Response.json({
			id: 'lab', name: 'Lab', slug: 'lab', state: 'stopped',
			enabled: false, runner: 'remote', command: 'https://example.invalid/mcp', args: [],
			env: {}, execution: 'detached', auth: 'bearer', tools: [], tools_count: 0, urls: {}, transports: {}
		});
		if (url === '/api/servers/lab/definition') return Response.json(definition);
		if (url === '/api/auth/status') return Response.json({});
		return new Response(null, { status: 404 });
	});
	const createObjectURL = vi.fn(() => 'blob:definition');
	vi.stubGlobal('URL', Object.assign(class extends URL {}, { createObjectURL, revokeObjectURL: vi.fn() }));
	const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
		expect(this.download).toBe('lab.definition.json');
	});
	const target = document.createElement('div');
	const page = mount(Detail, { target });
	const button = () => [...target.querySelectorAll('button')].find(b => b.textContent?.trim() === 'Export definition');
	try {
		await vi.waitFor(() => expect(button()).toBeDefined());
		button()!.click();
		await vi.waitFor(() => expect(createObjectURL).toHaveBeenCalledWith(
			expect.objectContaining({ type: 'application/json' })
		));
		expect(click).toHaveBeenCalledOnce();
	} finally {
		await unmount(page);
		click.mockRestore();
		vi.unstubAllGlobals();
	}
});
