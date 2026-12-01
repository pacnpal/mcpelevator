import { mount, unmount } from 'svelte';
import { expect, it, vi } from 'vitest';
import Edit from './+page.svelte';

vi.mock('$app/state', () => ({ page: { params: { id: 'mine' } } }));
vi.mock('$app/navigation', () => ({ goto: vi.fn() }));

it('shows one launch restart notice and says when health check edits take effect', async () => {
	const target = document.body.appendChild(document.createElement('div'));
	vi.stubGlobal('fetch', async (url: string) => {
		if (url === '/api/auth/status') return Response.json({ user: { role: 'member' } });
		if (url.startsWith('/api/servers/mine')) return Response.json({
			id: 'mine', slug: 'east', name: 'East', runner: 'remote',
			command: 'https://example.invalid/mcp', args: [], env: {},
			enabled: true, state: 'running', transports: { mcp_http: true },
			health_check_tool: 'health', health_check_interval_s: 60
		});
		return Response.json({}, { status: 404 });
	});
	const edit = mount(Edit, { target });
	const lifecycle = () => [...target.querySelectorAll<HTMLButtonElement>('button[role=tab]')]
		.find((button) => button.textContent?.trim() === 'Lifecycle');
	try {
		await vi.waitFor(() => expect(lifecycle()).toBeDefined());
		lifecycle()!.click();
		await vi.waitFor(() => {
			const panel = target.querySelector('[role=tabpanel]:not([hidden])');
			expect(panel?.textContent).toContain('Health check');
			expect(target.textContent?.match(/Saving[^.]*restarts the server/g)).toHaveLength(1);
			expect(target.textContent).toContain('Saving restarts the server when you change its launch configuration.');
			expect(panel?.textContent?.replace(/\s+/g, ' '))
				.toContain('Health check changes take effect on the next startup attempt or scheduled check, without a restart.');
		});
	} finally {
		await unmount(edit);
		target.remove();
		vi.unstubAllGlobals();
	}
});
