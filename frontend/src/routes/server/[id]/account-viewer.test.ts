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

it.each([
	{ inputStatus: 204, completed: true },
	{ inputStatus: 409, completed: true },
	{ inputStatus: 503, completed: true },
	{ inputStatus: 503, completed: false }
])('checks the same attempt after input $inputStatus with completion $completed', async ({ inputStatus, completed }) => {
	const { default: Viewer } = await import('#lib/components/AccountViewer.svelte');
	const { setToken, clearToken } = await import('#lib/auth.js');
	const endpoint = '/servers/desktop/account-setup/viewer';
	let inputCount = 0;
	let failedFrame = false;
	setToken('fixture-owner');
	vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
		if (new Headers(init?.headers).get('authorization') !== 'Bearer fixture-owner') return new Response(null, {status: 401});
		if (url === '/api/auth/status') return Response.json({authenticated: true});
		if (url === '/api' + endpoint && init?.method === 'GET') return Response.json({attempt: 'one', state: 'open'});
		if (url.endsWith('/one/input') && init?.method === 'POST') {
			inputCount++;
			return new Response(null, {status: inputStatus});
		}
		if (url.endsWith('/one/frame')) {
			if (!inputCount || !completed) return Response.json({state: 'open', jpeg: 'YWJj'});
			if (!failedFrame) {
				failedFrame = true;
				return Response.json({detail: 'Private display unavailable.'}, {status: 503});
			}
			return Response.json({state: 'signed-in'});
		}
		return new Response(null, {status: 404});
	});
	const target = document.createElement('div');
	const component = mount(Viewer, {target, props: {endpoint}});
	try {
		await vi.waitFor(() => expect(target.querySelector('img')?.getAttribute('src')).toBe('data:image/jpeg;base64,YWJj'));
		target.querySelector('button[aria-label="Interact with private browser"]')!.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true}));
		if (completed) {
			await vi.waitFor(() => expect(target.querySelector('[role="status"]')?.textContent).toBe('signed in'), {timeout: 2500});
			expect(failedFrame).toBe(true);
		} else {
			await vi.waitFor(() => expect(target.querySelector('button')?.textContent).toBe('Reconnect'));
			expect(target.querySelector('[role="status"]')?.textContent).toContain('503');
		}
		expect(inputCount).toBe(1);
	} finally {
		await unmount(component);
		clearToken();
		vi.unstubAllGlobals();
	}
});
