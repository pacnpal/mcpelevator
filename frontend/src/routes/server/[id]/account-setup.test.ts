import { mount, unmount } from 'svelte';
import { expect, it, vi } from 'vitest';
import Detail from './+page.svelte';

vi.mock('$app/state', () => ({ page: { params: { id: 'desktop' }, url: new URL('http://localhost/server/desktop') } }));
vi.mock('$app/navigation', () => ({ goto: vi.fn() }));

it('shows the serving-machine handoff on Server detail', async () => {
	vi.stubGlobal('fetch', async (url: string) => {
		if (url.endsWith('/account-setup')) return Response.json({
			state: 'manual', remedy: 'Sign in using the serving OS account.'
		});
		if (url === '/api/servers/desktop') return Response.json({
			id: 'desktop', name: 'Synthetic lists', runner: 'command', args: [], env: {},
			urls: {}, transports: {}, tools: [], state: 'stopped', enabled: false
		});
		return new Response("", { status: 503 });
	});
	const target = document.createElement('div');
	const component = mount(Detail, { target });
	try {
		await vi.waitFor(() => expect(target.textContent).toContain('Sign in using the serving OS account.'));
	} finally {
		await unmount(component);
		vi.unstubAllGlobals();
	}
});

it('lets the owner sign in on the named machine and displays its remedy', async () => {
	const detail = {
		id: 'desktop', name: 'Synthetic lists', runner: 'command', args: [], env: {},
		urls: {}, transports: {}, tools: [], state: 'stopped', enabled: false
	};
	const commands = { build: 'npm run build', login: 'node dist/cli.js login-browser',
		verify: 'node dist/cli.js status --validate', start: 'node dist/index.js', disconnect: 'node dist/cli.js logout' };
	vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
		if (url.endsWith('/account-setup/login') && init?.method === 'POST') {
			return Response.json({ state: 'missing-browser', remedy: 'Install Chromium on lab-desktop.' });
		}
		if (url.endsWith('/account-setup')) return Response.json({
			state: 'ready', provider: 'giftful/desktop', machine: 'lab-desktop', profile: 'mcpe-owner', commands
		});
		if (url === '/api/servers/desktop') return Response.json(detail);
		return new Response('', { status: 503 });
	});
	const target = document.createElement('div');
	const component = mount(Detail, { target });
	try {
		await vi.waitFor(() => expect(target.textContent).toContain('lab-desktop'));
		expect(target.textContent).toContain('mcpe-owner');
		expect(target.textContent).toContain('node dist/cli.js login-browser');
		target.querySelector<HTMLButtonElement>('button[aria-label="Sign in"]')!.click();
		await vi.waitFor(() => expect(target.textContent).toContain('Install Chromium on lab-desktop.'));
	} finally {
		await unmount(component);
		vi.unstubAllGlobals();
	}
});
