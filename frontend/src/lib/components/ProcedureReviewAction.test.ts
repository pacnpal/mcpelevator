import { mount, unmount } from 'svelte';
import { expect, it, vi } from 'vitest';
import ProcedureReviewAction from './ProcedureReviewAction.svelte';

it('inspects a disconnected published notebook target before requesting any edit review', async () => {
	const target = document.createElement('div');
	const locator = 'notebook-studio://workspace/lab/0/north/summary';
	const observe = vi.fn(async (_url: string, _init: RequestInit) => Response.json({
		stages: [{ stage: 'bridge', status: 'pass' }],
		native_locator: locator,
		native_target: { application: 'disconnected', document: 'open', execution_target: 'available' }
	}));
	vi.stubGlobal('fetch', observe);
	const component = mount(ProcedureReviewAction, { target, props: {
		serverId: 'lab',
		proposal: {
			review_path: '/api/blueprints/procedures/lab/revision-1/review',
			edit: { document: 'north', execution_target: 'kernel-1', cell: 'summary', replacement: 'private text' }
		}
	} });
	try {
		const check = [...target.querySelectorAll('button')].find(b => b.textContent?.trim() === 'Check native handoff');
		expect(check).toBeDefined();
		check!.click();
		await vi.waitFor(() => expect(target.textContent).toContain('Application disconnected'));
		expect(target.textContent).toContain('Bridge online');
		expect(target.textContent).toContain(locator);
		const posts = observe.mock.calls.filter(([, init]) => init?.method === 'POST');
		expect(posts).toHaveLength(1);
		const [url, init] = posts[0];
		expect(url).toBe('/api/blueprints/procedures/lab/revision-1/inspect');
		expect(JSON.parse(String(init.body))).toEqual({ document: 'north', execution_target: 'kernel-1', cell: 'summary' });
		expect(target.querySelector('a[href^="/?review="]')).toBeNull();
	} finally {
		await unmount(component);
		vi.unstubAllGlobals();
	}
});
