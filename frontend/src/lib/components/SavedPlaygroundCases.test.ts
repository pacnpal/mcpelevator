import { flushSync, mount, unmount } from 'svelte';
import { afterEach, expect, it, vi } from 'vitest';
import SavedPlaygroundCases from './SavedPlaygroundCases.svelte';

afterEach(() => {
	vi.unstubAllGlobals();
	document.body.replaceChildren();
});

it('authors synthetic inputs and sends them only when explicitly saved', async () => {
	const cases = '/api/servers/srv-1/playground/cases';
	let saved: unknown;
	const fetchBoundary = vi.fn(async (url: string, init?: RequestInit) => {
		if (url === '/api/auth/status') return Response.json({ required: false });
		if (url === cases) return Response.json([]);
		const payload = JSON.parse(String(init?.body));
		saved = { method: init?.method, payload };
		return Response.json({
			...payload, id: 'case-1', route: '/s/lab/mcp', contract_revision: 'revision-1',
			upstream_name: 'echo', pending_run_id: null
		});
	});
	vi.stubGlobal('fetch', fetchBoundary);
	const component = mount(SavedPlaygroundCases, {
		target: document.body,
		props: {
			serverId: 'srv-1', route: '/s/lab/mcp', toolNames: ['echo'],
			runnable: true, requiresToken: false
		}
	});
	try {
		const button = (label: string) => [...document.querySelectorAll('button')]
			.find((element) => element.textContent?.trim() === label);
		await vi.waitFor(() => expect(button('New case')?.disabled).toBe(false));
		button('New case')?.click();
		flushSync();
		function enter(label: string, value: string) {
			const element = Array.from(document.querySelectorAll('label'))
				.find((candidate) => candidate.textContent?.trim().startsWith(label));
			const input = element?.querySelector('input, textarea') as HTMLInputElement;
			input.value = value;
			input.dispatchEvent(new Event('input', { bubbles: true }));
		}
		enter('Case name', 'Fixture echo');
		enter('Synthetic arguments', '{"sample":"fixture-only"}');
		enter('Assertions', '[{"pointer":"/structuredContent/sample","equals":"fixture-only"}]');
		expect(saved).toBeUndefined();
		button('Save case')?.click();
		await vi.waitFor(() => expect(saved).toEqual({
			method: 'PUT',
			payload: {
				label: 'Fixture echo', tool_name: 'echo', arguments: { sample: 'fixture-only' },
				assertions: [{ pointer: '/structuredContent/sample', equals: 'fixture-only' }],
				timeout_s: 60
			}
		}));
	} finally {
		await unmount(component);
	}
});
