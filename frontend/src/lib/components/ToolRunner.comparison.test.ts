import { flushSync, mount, unmount } from 'svelte';
import { afterEach, expect, it, vi } from 'vitest';

import ToolRunner from './ToolRunner.svelte';

vi.mock('$app/navigation', () => ({ goto: vi.fn() }));

const scope = 'a'.repeat(64);
const endpoint = '/api/servers/north/tools/compare_runs/call';
let component: ReturnType<typeof mount> | undefined;

function openServer(context = scope, serverId = 'north', target = document.body) {
	component = mount(ToolRunner, {
		target,
		props: { serverId, runnable: true, tool: {
			name: 'compare_runs', description: '', comparison_scope: context
		} }
	});
	flushSync();
}

function button(text: string, target = document.body) {
	return [...target.querySelectorAll('button')].find(b => b.textContent?.trim() === text);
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

it('recovers each outstanding comparison started from two open tabs', async () => {
	const ids: string[] = [];
	vi.stubGlobal('fetch', async (url: string, init: RequestInit) => {
		if (url === '/api/auth/status') return Response.json({ required: false });
		const { arguments: args } = JSON.parse(String(init.body));
		if (args.job_action === 'start') ids.push(args.request_id);
		else expect(args.job_action).toBe('status');
		return result('completed', 'Receipt for run ' + (1 + ids.indexOf(args.request_id)));
	});
	const aside = document.createElement('aside');
	document.body.append(aside);
	openServer(scope, 'north', aside);
	const other = component!;
	openServer();
	const startOther = button('Start comparison', aside)!;
	const startHere = [...document.querySelectorAll('button')].find(b =>
		!aside.contains(b) && b.textContent?.trim() === 'Start comparison')!;
	startOther.click();
	startHere.click();
	await vi.waitFor(() => expect(document.body.textContent).toContain('Receipt for run 2'));
	await unmount(other);
	await unmount(component!);
	openServer();
	const selector = document.querySelector<HTMLSelectElement>('select[aria-label="Saved comparisons"]');
	expect(selector).toBeTruthy();
	const saved = [...selector!.options].filter(o => o.value);
	expect(saved).toHaveLength(2);
	expect(saved[0].textContent).not.toEqual(saved[1].textContent);
	const receipts = new Set<string>();
	for (const option of saved) {
		selector!.value = option.value;
		selector!.dispatchEvent(new Event('change', { bubbles: true }));
		flushSync();
		button('Reopen saved comparison')!.click();
		await vi.waitFor(() => expect(document.body.textContent).toMatch(/Receipt for run [12]/));
		receipts.add(document.body.textContent!.match(/Receipt for run [12]/)![0]);
	}
	expect(receipts.size).toBe(2);
	expect(new Set(ids).size).toBe(2);
	expect(ids).toHaveLength(2);
});

it('declines or cancels saved input and reopens its terminal receipt', async () => {
	const jobs = new Map<string, string>();
	vi.stubGlobal('fetch', async (url: string, init: RequestInit) => {
		if (url === '/api/auth/status') return Response.json({ required: false });
		const { arguments: args } = JSON.parse(String(init.body));
		if (args.job_action === 'start') {
			expect(jobs.has(args.request_id)).toBe(false);
			jobs.set(args.request_id, 'input_required');
		} else {
			expect(jobs.has(args.request_id)).toBe(true);
			if (args.job_action === 'decline') jobs.set(args.request_id, 'declined');
			else if (args.job_action === 'cancel') jobs.set(args.request_id, 'cancelled');
			else expect(args.job_action).toBe('status');
		}
		const status = jobs.get(args.request_id)!;
		return result(status, 'Publisher receipt: ' + status);
	});
	openServer();
	for (const [action, terminal] of [['Decline comparison', 'declined'], ['Cancel comparison', 'cancelled']]) {
		button('Start comparison')!.click();
		await vi.waitFor(() => expect(button('Answer in ms')).toBeDefined());
		await unmount(component!);
		openServer();
		button('Reopen saved comparison')!.click();
		await vi.waitFor(() => expect(button('Answer in ms')).toBeDefined());
		expect(button(action)).toBeDefined();
		button(action)!.click();
		await vi.waitFor(() => expect(document.body.textContent).toContain('Publisher receipt: ' + terminal));
		expect(button('Answer in ms')).toBeUndefined();
		expect(button(action)).toBeUndefined();
		await unmount(component!);
		openServer();
		button('Reopen saved comparison')!.click();
		await vi.waitFor(() => expect(document.body.textContent).toContain('Publisher receipt: ' + terminal));
		button('Forget comparison')!.click();
		flushSync();
	}
	expect([...jobs.values()]).toEqual(['declined', 'cancelled']);
});

it('opens the cited cells of a saved comparison at its displayed revision', async () => {
	const revision = 'd'.repeat(64);
	const uri = 'notebook://north/cells/' + revision;
	let changed = false;
	vi.stubGlobal('fetch', async (url: string, init: RequestInit) => {
		if (url === '/api/auth/status') return Response.json({ required: false });
		if (url === endpoint) return Response.json({
			is_error: false, duration_ms: 1, structured_content: {status: 'completed'},
			content: [{ type: 'resource_link', uri, name: 'Cited notebook cells',
				artifact: { kind: 'source', revision, handle: 'exact-cells' } }]
		});
		expect(url).toBe('/api/servers/north/library/read');
		expect(JSON.parse(String(init.body))).toEqual({handle: 'exact-cells'});
		return changed ? Response.json({}, {status: 404}) : Response.json({
			uri, contents: [{uri, mime_type: 'text/plain', text: 'Run A: 450 ms'}], truncated: false
		});
	});
	openServer();
	button('Start comparison')!.click();
	await vi.waitFor(() => expect(document.body.textContent).toContain('Revision ' + revision));
	await unmount(component!);
	openServer();
	button('Reopen saved comparison')!.click();
	await vi.waitFor(() => expect(document.body.textContent).toContain('Revision ' + revision));
	expect(button('Open cited cells')).toBeDefined();
	button('Open cited cells')!.click();
	await vi.waitFor(() => expect(document.body.textContent).toContain('Run A: 450 ms'));
	changed = true;
	button('Open cited cells')!.click();
	await vi.waitFor(() => expect(document.body.textContent).toContain('Revision ' + revision + ' unavailable.'));
	expect(document.body.textContent).not.toContain('Run A: 450 ms');
});

it('retains the saved reference when a job check requires a fresh sign-in', async () => {
	let authenticated = true;
	const requests: string[] = [];
	vi.stubGlobal('fetch', async (url: string, init: RequestInit) => {
		if (url === '/api/auth/status') return Response.json({required: true, authenticated});
		const { arguments: args } = JSON.parse(String(init.body));
		requests.push(args.request_id);
		if (!authenticated) return Response.json({}, {status: 401});
		return result('completed', 'Original receipt');
	});
	openServer();
	button('Start comparison')!.click();
	await vi.waitFor(() => expect(document.body.textContent).toContain('Original receipt'));
	authenticated = false;
	button('Reopen saved comparison')!.click();
	await vi.waitFor(() => expect(document.body.textContent).toContain('Sign in again'));
	expect(document.body.textContent).not.toContain('Original receipt');
	await unmount(component!);
	authenticated = true;
	openServer();
	button('Reopen saved comparison')!.click();
	await vi.waitFor(() => expect(document.body.textContent).toContain('Original receipt'));
	expect(new Set(requests).size).toBe(1);
});
