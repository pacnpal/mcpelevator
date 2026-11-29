import { flushSync, mount, unmount } from 'svelte';
import { afterEach, expect, it, vi } from 'vitest';
import SavedPlaygroundCases from './SavedPlaygroundCases.svelte';

afterEach(() => {
	vi.unstubAllGlobals();
	document.body.replaceChildren();
});

it.each([false, true])('saves the explicitly selected publication requirement (%s)', async (required) => {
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
			runnable: true, requiresToken: false, publication: true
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
		if (required) {
			const box = Array.from(document.querySelectorAll('label')).find(label =>
				label.textContent?.includes('Required for publication'))?.querySelector('input');
			expect(box?.type).toBe('checkbox');
			box!.click();
			flushSync();
			enter('Required group', 'science');
		}
		expect(saved).toBeUndefined();
		button('Save case')?.click();
		await vi.waitFor(() => expect(saved).toEqual({
			method: 'PUT',
			payload: {
				label: 'Fixture echo', tool_name: 'echo', arguments: { sample: 'fixture-only' },
				assertions: [{ pointer: '/structuredContent/sample', equals: 'fixture-only' }],
				timeout_s: 60,
				...(required ? { required_for_publication: true, publication_group: 'science' } : {})
			}
		}));
	} finally {
		await unmount(component);
	}
});

it('runs a saved case through the selected group and displays the effective member', async () => {
	const cases = '/api/servers/srv-1/playground/cases';
	const fetchBoundary = vi.fn(async (url: string, init?: RequestInit) => {
		if (url === '/api/auth/status') return Response.json({ required: false });
		if (url === cases) return Response.json([{
			id: 'case-1', label: 'Fixture echo', tool_name: 'echo', route: '/s/lab/mcp',
			contract_revision: 'revision-1', upstream_name: 'echo', pending_run_id: null
		}]);
		expect(url).toBe(`${cases}/case-1/run?group=research`);
		expect(new Headers(init?.headers).get('X-MCPE-Verification-Token')).toBe('fixture-group-token');
		return Response.json({
			status: 'passed',
			target: { route: '/g/research/mcp', server_id: 'srv-1', server_slug: 'lab',
				tool_name: 'lab_echo', upstream_name: 'echo' }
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
		const select = await vi.waitFor(() => {
			const field = document.querySelector<HTMLSelectElement>('select[aria-label="Verification route"]');
			expect(field).not.toBeNull();
			return field!;
		});
		select.value = 'group';
		select.dispatchEvent(new Event('change', { bubbles: true }));
		flushSync();
		for (const [name, value] of Object.entries({
			'Group name': 'research', 'Group endpoint token': 'fixture-group-token'
		})) {
			const label = Array.from(document.querySelectorAll('label'))
				.find((element) => element.textContent?.trim().startsWith(name));
			const input = label?.querySelector('input');
			expect(input).toBeDefined();
			input!.value = value;
			input!.dispatchEvent(new Event('input', { bubbles: true }));
		}
		flushSync();
		const run = Array.from(document.querySelectorAll('button'))
			.find((button) => button.textContent?.trim() === 'Run case');
		run?.click();
		await vi.waitFor(() => {
			const result = document.querySelector('[role="status"]')?.textContent;
			expect(result).toContain('Passed');
			expect(result).toContain('/g/research/mcp');
			expect(result).toContain('Member lab');
			expect(result).toContain('lab_echo');
		});
	} finally {
		await unmount(component);
	}
});
