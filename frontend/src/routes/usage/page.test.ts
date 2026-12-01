import { flushSync, mount, unmount } from 'svelte';
import { afterEach, expect, it, vi } from 'vitest';

import type { InstanceUsage } from '#lib/types.js';
import Usage from './+page.svelte';
import { page } from '../login/fakePage.svelte';

vi.mock('$app/state', async () => ({ page: (await import('../login/fakePage.svelte')).page }));
vi.mock('$app/navigation', () => ({
	goto: async (url: string | URL) => navigate(url)
}));

function navigate(url: string | URL) {
	window.history.replaceState(null, '', url);
	page.url = new URL(window.location.href);
}

const usage: InstanceUsage = {
	since: '2026-12-01T00:00:00Z',
	bucket_seconds: 86400,
	tool_calls: 3,
	other_requests: 0,
	last_call_at: '2026-12-01T01:00:00Z',
	active_servers: 1,
	servers: [],
	tools: [
		{ server_id: 'weather', slug: 'weather', tool: 'forecast', calls: 3, last_call_at: '2026-12-01T01:00:00Z', known: true },
		{ server_id: 'weather', slug: 'weather', tool: 'radar', calls: 0, last_call_at: null, known: true }
	],
	series: [],
	series_by_server: [],
	hourly: []
};

let component: ReturnType<typeof mount> | undefined;

afterEach(() => {
	if (component) void unmount(component);
	document.body.replaceChildren();
	vi.unstubAllGlobals();
	navigate('/');
});

async function render(url = '/usage', waitForUsage = Promise.resolve()) {
	navigate(url);
	vi.stubGlobal('fetch', async (path: string) => {
		switch (new URL(path, window.location.origin).pathname) {
			case '/api/auth/status':
				return Response.json({});
			case '/api/usage':
				await waitForUsage;
				return Response.json(usage);
			case '/api/usage/export':
				return new Response(null, { status: 403 });
		}
		throw new Error(`Unexpected request ${path}`);
	});
	const target = document.createElement('div');
	document.body.append(target);
	component = mount(Usage, { target });
	await vi.waitFor(() => {
		flushSync();
		expect(target.textContent).toContain('forecast');
	});
	return target;
}

it('opens on tools that were called in the selected window', async () => {
	const target = await render();
	expect(target.textContent).not.toContain('radar');
});

it('shares the visibility of unused tools through the URL', async () => {
	const target = await render('/usage?view=test#breakdown');
	const toggle = target.querySelector<HTMLInputElement>('label:has(input[type=checkbox]) input');
	expect(toggle?.parentElement?.textContent).toContain('Show unused tools');
	toggle?.click();
	flushSync();
	expect(window.location.search).toBe('?view=test&unused=1');
	expect(window.location.hash).toBe('#breakdown');
	expect(target.textContent).toContain('radar');

	navigate('/usage?view=test#breakdown');
	flushSync();
	expect(toggle?.checked).toBe(false);
	expect(target.textContent).not.toContain('radar');
});


it('scrolls to Activity when delayed data arrives and when the operator returns to its fragment', async () => {
	const seen: string[] = [];
	const original = Object.getOwnPropertyDescriptor(Element.prototype, 'scrollIntoView');
	Object.defineProperty(Element.prototype, 'scrollIntoView', {
		configurable: true,
		value(this: Element) { seen.push(this.id); }
	});
	try {
		const { promise, resolve } = Promise.withResolvers<void>();
		const ready = render('/usage#activity', promise);
		flushSync();
		expect(document.querySelector('#activity')).toBeNull();
		resolve();
		await ready;
		expect(seen).toEqual(['activity']);

		navigate('/usage?unused=1#activity');
		flushSync();
		expect(seen).toEqual(['activity']);
		navigate('/usage');
		flushSync();
		navigate('/usage#activity');
		flushSync();
		expect(seen).toEqual(['activity', 'activity']);
	} finally {
		if (original) Object.defineProperty(Element.prototype, 'scrollIntoView', original);
		else Reflect.deleteProperty(Element.prototype, 'scrollIntoView');
	}
});
