import { mount, unmount } from 'svelte';
import { expect, it, vi } from 'vitest';
import { page } from '../login/fakePage.svelte';
import RouteHarness from '../groups/RouteHarness.svelte';
import Help from './help/+page.svelte';
import About from './about/+page.svelte';

vi.mock('$app/state', async () => ({page: (await import('../login/fakePage.svelte')).page}));

it.each(['member', 'admin'])('keeps Help and About accessible to the %s with scoped reference data', async role => {
	vi.stubGlobal('fetch', async (url: string) => {
		if (url === '/api/auth/status') return Response.json({authenticated:true, user:{role, name:'Riley'}});
		if (url === '/api/settings') return Response.json({scim_base_url:'https://box.example/scim/v2'});
		if (url === '/api/servers') return Response.json([{id:'mine', slug:'mine', runner:'command'}]);
		return new Response(null,{status:404});
	});
	try {
		for (const [path, Route] of [['/help',Help],['/about',About]] as const) {
			page.url = new URL(path,window.location.href);
			const target = document.createElement('div');
			const component = mount(RouteHarness,{target,props:{Route}});
			try {
				await vi.waitFor(() => expect(target.querySelector(`nav a[href="${path}"]`)?.getAttribute('aria-current')).toBe('page'));
				if (path === '/help') {
					await vi.waitFor(() => expect(target.querySelector('a[href="/tokens#create-token"]')).toBeTruthy());
					expect(Boolean(target.querySelector('a[href="/users#create-user"]'))).toBe(role === 'admin');
				} else {
					await vi.waitFor(() => expect(target.querySelector('main')?.textContent).toContain('Riley'));
					expect(target.querySelector('main')?.textContent).toContain('https://box.example');
				}
			} finally { await unmount(component); }
		}
	} finally { vi.unstubAllGlobals(); }
});
