import { mount, unmount } from 'svelte';
import { expect, it, vi } from 'vitest';
import Detail from './+page.svelte';

vi.mock('$app/state', () => ({ page: { params: { id: 'desktop' }, url: new URL('http://localhost/server/desktop') } }));
vi.mock('$app/navigation', () => ({ goto: vi.fn() }));

it('opens the private sign-in browser from Server detail', async () => {
	const endpoint = '/api/servers/desktop/account-setup';
	vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
		if (url === endpoint) return Response.json({ state: 'ready', dashboard_viewer: true, commands: { login: 'lists login' } });
		if (url === endpoint + '/viewer') return Response.json(init?.method === 'POST' ? { attempt: 'one' } : { state: 'idle' });
		if (url === endpoint + '/viewer/one/frame') return Response.json({ state: 'open', jpeg: 'YWJj' });
		if (url === '/api/servers/desktop') return Response.json({
			id: 'desktop', name: 'Lists', runner: 'command', args: [], env: {}, tools: [],
			urls: {}, transports: {}, state: 'stopped', enabled: false
		});
		return new Response('', { status: 503 });
	});
	const target = document.createElement('div');
	const component = mount(Detail, { target });
	try {
		await vi.waitFor(() => expect(target.textContent).toContain('Sign in here'));
		Array.from(target.querySelectorAll('button')).find(b => b.textContent?.includes('Sign in here'))!.click();
		await vi.waitFor(() => expect(target.querySelector('img[alt="Private sign-in browser"]')?.getAttribute('src')).toBe('data:image/jpeg;base64,YWJj'));
	} finally {
		await unmount(component);
		vi.unstubAllGlobals();
	}
});

it('keeps serving-desktop sign-in available when both displays are present', async () => {
	vi.stubGlobal('fetch', async (url: string) => {
		if (url.endsWith('/account-setup')) return Response.json({
			state: 'ready', dashboard_viewer: true, desktop_display: true, commands: { login: 'lists login' }
		});
		if (url.endsWith('/viewer')) return Response.json({ state: 'idle' });
		if (url === '/api/servers/desktop') return Response.json({
			id: 'desktop', name: 'Lists', runner: 'command', args: [], env: {}, tools: [],
			urls: {}, transports: {}, state: 'stopped', enabled: false
		});
		return new Response('', { status: 503 });
	});
	const target = document.createElement('div');
	const component = mount(Detail, { target });
	try {
		await vi.waitFor(() => expect(target.textContent).toContain('Sign in here'));
		expect(target.querySelector('button[aria-label="Sign in"]')).toBeTruthy();
	} finally {
		await unmount(component);
		vi.unstubAllGlobals();
	}
});
