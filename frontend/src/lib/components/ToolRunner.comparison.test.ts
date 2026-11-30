import { flushSync, mount, unmount } from 'svelte';
import { afterEach, expect, it, vi } from 'vitest';

import ToolRunner from './ToolRunner.svelte';

const scope = 'a'.repeat(64);
const endpoint = '/api/servers/north/tools/compare_runs/call';
let component: ReturnType<typeof mount> | undefined;

function openServer(context = scope, serverId = 'north') {
	component = mount(ToolRunner, {
		target: document.body,
		props: { serverId, runnable: true, tool: {
			name: 'compare_runs', description: '', comparison_scope: context
		} }
	});
	flushSync();
}

function button(text: string) {
	return [...document.querySelectorAll('button')].find(b => b.textContent?.trim() === text);
}

function result(status: string, text: string) {
	return Response.json({ is_error: false, duration_ms: 4,
		content: [{ type: 'text', text }], structured_content: { status, choices: ['ms', 's'] } });
}

afterEach(async () => {
	if (component) await unmount(component);
	document.body.replaceChildren();
	localStorage.clear();
	vi.unstubAllGlobals();
});

it('starts a comparison and answers its units question without asking for a job ID', async () => {
	let started: string | undefined;
	vi.stubGlobal('fetch', async (url: string, init: RequestInit) => {
		if (url === '/api/auth/status') return Response.json({ required: false });
		expect(url).toBe(endpoint);
		const { arguments: args, comparison_scope } = JSON.parse(String(init.body));
		expect(comparison_scope).toBe(scope);
		if (args.job_action === 'start') {
			expect(args.request_id).toMatch(/^[a-z0-9-]{20,64}$/i);
			started = args.request_id;
			return result('input_required', 'North: choose ms or s');
		}
		expect(args).toEqual({ request_id: started, job_action: 'answer', units: 'ms' });
		return result('completed', 'North difference: 250 ms');
	});
	openServer();
	expect(button('Start comparison')).toBeDefined();
	button('Start comparison')!.click();
	await vi.waitFor(() => expect(document.body.textContent).toContain('North: choose ms or s'));
	button('Answer in ms')!.click();
	await vi.waitFor(() => expect(document.body.textContent).toContain('North difference: 250 ms'));
});

it('reopens the saved job for the original dashboard context without storing notebook content', async () => {
	let job: string | undefined;
	vi.stubGlobal('fetch', async (url: string, init: RequestInit) => {
		if (url === '/api/auth/status') return Response.json({ required: false });
		expect(url).toBe(endpoint);
		const { arguments: args } = JSON.parse(String(init.body));
		if (args.job_action === 'start' && !job) {
			job = args.request_id;
			return result('input_required', 'Private notebook title');
		}
		expect(args).toEqual({ job_action: 'status', request_id: job });
		return result('completed', 'Original finding: 250 ms');
	});
	openServer();
	button('Start comparison')!.click();
	await vi.waitFor(() => expect(document.body.textContent).toContain('Private notebook title'));
	await unmount(component!);
	expect(JSON.stringify(localStorage)).not.toContain('Private notebook title');
	openServer('b'.repeat(64), 'south');
	expect(button('Reopen saved comparison')).toBeUndefined();
	await unmount(component!);
	openServer();
	expect(button('Reopen saved comparison')).toBeDefined();
	button('Reopen saved comparison')!.click();
	await vi.waitFor(() => expect(document.body.textContent).toContain('Original finding: 250 ms'));
});

it.each(['expiry', 'revocation'])('discards an unavailable saved comparison after %s', async reason => {
	let calls = 0;
	vi.stubGlobal('fetch', async (url: string) => {
		if (url === '/api/auth/status') return Response.json({ required: false });
		if (++calls === 1) return result('input_required', 'Private notebook title');
		if (reason === 'revocation') return Response.json({ detail: 'server not found' }, { status: 404 });
		return Response.json({ is_error: true, duration_ms: 1, structured_content: null,
			content: [{ type: 'text', text: 'Comparison job lost or unavailable' }] });
	});
	openServer();
	button('Start comparison')!.click();
	await vi.waitFor(() => expect(button('Answer in ms')).toBeDefined());
	button('Reopen saved comparison')!.click();
	await vi.waitFor(() => expect(document.body.textContent).toContain('Saved comparison unavailable'));
	expect(document.body.textContent).not.toContain('Private notebook title');
	expect(button('Start comparison')).toBeDefined();
	await unmount(component!);
	openServer();
	expect(button('Reopen saved comparison')).toBeUndefined();
	expect(calls).toBe(2);
});

it('expires the browser bookmark at the original 24-hour deadline', async () => {
	const now = Date.now();
	const clock = vi.spyOn(Date, 'now').mockReturnValue(now);
	try {
		vi.stubGlobal('fetch', async (url: string) => url === '/api/auth/status'
			? Response.json({ required: false }) : result('input_required', 'Choose units'));
		openServer();
		button('Start comparison')!.click();
		await vi.waitFor(() => expect(button('Answer in ms')).toBeDefined());
		await unmount(component!);
		clock.mockReturnValue(now + 24 * 60 * 60 * 1000);
		openServer();
		expect(button('Reopen saved comparison')).toBeUndefined();
		expect(document.body.textContent).toContain('Saved comparison expired');
		expect(button('Start comparison')).toBeDefined();
	} finally {
		clock.mockRestore();
	}
});
