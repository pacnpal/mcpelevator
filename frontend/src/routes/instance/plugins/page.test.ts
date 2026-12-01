import { mount, unmount } from 'svelte';
import { expect, it, vi } from 'vitest';
import { page } from '../../login/fakePage.svelte';
import Route from './RouteHarness.svelte';

vi.mock('$app/state', async () => ({page: (await import('../../login/fakePage.svelte')).page}));

it.each(['admin','member'])('opens the Plugins destination with the %s navigation and permissions', async role => {
	page.url = new URL('/instance/plugins', window.location.href);
	const calls: string[] = [];
	vi.stubGlobal('fetch', async (url: string) => {
		calls.push(url);
		if (url === '/api/auth/status') return Response.json({authenticated:true, user:{role}});
		if (url === '/api/settings/plugins') return Response.json([]);
		if (url === '/api/settings/plugins/recovery') return Response.json({recovery_mode:false, packages:[]});
		return new Response(null,{status:404});
	});
	const target = document.createElement('div');
	const component = mount(Route, {target});
	try {
		const destination = () => target.querySelector('nav a[href="/instance/plugins"]');
		if (role === 'admin') {
			await vi.waitFor(() => expect(target.textContent).toContain('No plugin packages mounted.'));
			expect(destination()?.getAttribute('aria-current')).toBe('page');
			expect(target.textContent).toContain('Install from GitHub');
		} else {
			await vi.waitFor(() => expect(target.textContent).toContain('Administrator access required'));
			expect(destination()).toBeNull();
			expect(calls).not.toContain('/api/settings/plugins');
		}
	} finally {
		await unmount(component);
		vi.unstubAllGlobals();
	}
});
