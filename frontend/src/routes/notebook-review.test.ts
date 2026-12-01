import { mount, tick, unmount } from 'svelte';
import { fromStore, writable } from 'svelte/store';
import NotebookReview from '#lib/components/NotebookReview.svelte';
import { afterEach, expect, it, vi } from 'vitest';
import Dashboard from './+page.svelte';

vi.mock('$app/state', () => ({ page: { url: new URL('http://localhost/?review=review-42') } }));
vi.mock('$app/navigation', () => ({ goto: vi.fn(), beforeNavigate: vi.fn() }));

const review = {
	operation_id: 'review-42', status: 'pending', server_id: 'lab-a', blueprint: 'org/notebook',
	target: { document: 'north', execution_target: 'kernel-1', cell: 'summary' },
	before: 'sum(samples)', replacement: 'mean(samples)', expected_revision: 'rev-7',
	expires_at: 1800086400
};
let dispose: () => Promise<void>;
afterEach(async () => { await dispose?.(); vi.unstubAllGlobals(); });

function open(decision?: (url: string) => Response, status = review.status, native_locator?: string) {
	vi.stubGlobal('fetch', async (url: string, init: RequestInit) => {
		if (init.method === 'POST' && decision) return decision(url);
		if (url === '/api/blueprints/changes/review-42') return Response.json({ ...review, status, native_locator });
		if (url === '/api/servers') return Response.json([]);
		if (url === '/api/auth/status') return Response.json({});
		return new Response(null, { status: 404 });
	});
	const target = document.createElement('div');
	const component = mount(Dashboard, { target });
	dispose = () => unmount(component);
	return target;
}

it('shows the exact notebook target and change from the dashboard link', async () => {
	const target = open();
	await vi.waitFor(() => expect(target.textContent).toContain('rev-7'));
	for (const text of ['lab-a', 'org/notebook', 'north', 'kernel-1', 'summary', 'sum(samples)', 'mean(samples)']) {
		expect(target.textContent).toContain(text);
	}
});

it('approves only the reviewed operation on an explicit click', async () => {
	const decide = vi.fn(() => Response.json({ status: 'applied', revision: 'rev-8' }));
	const target = open(decide);
	await vi.waitFor(() => expect(target.textContent).toContain('rev-7'));
	expect(decide).not.toHaveBeenCalled();
	const button = [...target.querySelectorAll('button')].find(b => b.textContent?.trim() === 'Approve edit');
	expect(button).toBeDefined();
	button!.click();
	await vi.waitFor(() => expect(target.textContent).toContain('applied'));
	expect(decide).toHaveBeenCalledExactlyOnceWith('/api/blueprints/org/notebook/servers/lab-a/changes/review-42/apply');
});

it('declines the reviewed operation and removes approval', async () => {
	const decide = vi.fn(() => Response.json({ status: 'declined' }));
	const target = open(decide);
	await vi.waitFor(() => expect(target.textContent).toContain('rev-7'));
	const button = [...target.querySelectorAll('button')].find(b => b.textContent?.trim() === 'Decline edit');
	expect(button).toBeDefined();
	button!.click();
	await vi.waitFor(() => expect(target.textContent).toContain('declined'));
	expect(target.textContent).not.toContain('Approve edit');
	expect(decide).toHaveBeenCalledExactlyOnceWith('/api/blueprints/changes/review-42/decline');
});

it('accepts an operation ID on the dashboard', () => {
	const target = open();
	const form = target.querySelector('input[name="review"]')?.closest('form');
	expect(form?.method).toBe('get');
	expect(new URL(form!.action).pathname).toBe('/');
});

it('lets the owner check the provider outcome after an uncertain approval', async () => {
	const post = vi.fn()
		.mockReturnValueOnce(Response.json({ status: 'reconciliation_required' }))
		.mockReturnValueOnce(Response.json({ status: 'applied', revision: 'rev-8' }));
	const target = open(post);
	const button = (name: string) => [...target.querySelectorAll('button')].find(b => b.textContent?.trim() === name);
	await vi.waitFor(() => expect(button('Approve edit')).toBeDefined());
	button('Approve edit')!.click();
	await vi.waitFor(() => expect(target.textContent).toContain('reconciliation_required'));
	expect(button('Approve edit')).toBeUndefined();
	expect(post).toHaveBeenCalledTimes(1);
	expect(button('Check edit outcome')).toBeDefined();
	button('Check edit outcome')!.click();
	await vi.waitFor(() => expect(target.textContent).toContain('Applied revision rev-8'));
	expect(post).toHaveBeenNthCalledWith(2, '/api/blueprints/org/notebook/servers/lab-a/changes/review-42/apply');
	expect(button('Check edit outcome')).toBeUndefined();
});

it('reopens an uncertain edit for an explicit receipt check', async () => {
	const post = vi.fn(() => Response.json({ status: 'conflict' }));
	const target = open(post, 'reconciliation_required');
	await vi.waitFor(() => expect(target.textContent).toContain('Check edit outcome'));
	expect(post).not.toHaveBeenCalled();
	const check = [...target.querySelectorAll('button')].find(b => b.textContent?.trim() === 'Check edit outcome')!;
	check.click();
	await vi.waitFor(() => expect(target.textContent).toContain('conflict'));
	expect(post).toHaveBeenCalledExactlyOnceWith('/api/blueprints/org/notebook/servers/lab-a/changes/review-42/apply');
});

it('shows the healthy bridge and independent native status with a copyable bound locator', async () => {
	const locator = 'notebook-studio://workspace/lab-a/0/north/summary';
	const clipboard = vi.fn().mockResolvedValue(undefined);
	vi.stubGlobal('navigator', { clipboard: { writeText: clipboard } });
	const post = vi.fn(() => Response.json({
		stages: [{ stage: 'bridge', status: 'pass', evidence: 'Bridge returned an HTTP response.' }],
		native_target: { application: 'disconnected', document: 'closed', execution_target: 'unknown' }
	}));
	const target = open(post, 'pending', locator);
	await vi.waitFor(() => expect(target.textContent).toContain(locator));
	target.querySelector<HTMLButtonElement>('button[aria-label="Copy native locator URL"]')!.click();
	await vi.waitFor(() => expect(clipboard).toHaveBeenCalledWith(locator));
	const check = [...target.querySelectorAll('button')].find(b => b.textContent?.trim() === 'Check native handoff')!;
	check.click();
	await vi.waitFor(() => expect(target.textContent).toContain('Application disconnected'));
	for (const text of ['Bridge online', 'Document closed', 'Execution target unknown']) {
		expect(target.textContent).toContain(text);
	}
	expect(post).toHaveBeenCalledExactlyOnceWith('/api/blueprints/changes/review-42/diagnostics');
});

it('discards a late native status response after switching operations', async () => {
	const operation = writable('review-42');
	const current = fromStore(operation);
	let finishOld!: (response: Response) => void;
	let oldSignal: AbortSignal | null | undefined;
	const late = new Promise<Response>(resolve => { finishOld = resolve; });
	vi.stubGlobal('fetch', async (url: string, init: RequestInit) => {
		if (url.endsWith('/review-42/diagnostics')) {
			oldSignal = init.signal;
			return late;
		}
		if (url.endsWith('/review-42') || url.endsWith('/review-43')) {
			const document = url.endsWith('/review-42') ? 'north' : 'south';
			return Response.json({
				...review, target: {...review.target, document},
				native_locator: `notebook-studio://workspace/lab-a/0/${document}/summary`
			});
		}
		return new Response(null, { status: 404 });
	});
	const target = document.createElement('div');
	const component = mount(NotebookReview, { target, props: { get operationId() { return current.current; } } });
	dispose = () => unmount(component);
	const button = () => [...target.querySelectorAll('button')].find(b => b.textContent?.trim() === 'Check native handoff');
	await vi.waitFor(() => expect(button()).toBeDefined());
	button()!.click();
	await vi.waitFor(() => expect(oldSignal).toBeDefined());
	operation.set('review-43');
	await vi.waitFor(() => expect(target.textContent).toContain('/south/summary'));
	expect(oldSignal?.aborted).toBe(true);
	finishOld(Response.json({
		stages: [{ stage: 'bridge', status: 'pass' }],
		native_locator: 'notebook-studio://workspace/lab-a/0/north/summary',
		native_target: { application: 'disconnected', document: 'closed', execution_target: 'unavailable' }
	}));
	await late;
	await tick();
	expect(target.textContent).toContain('/south/summary');
	expect(target.textContent).not.toContain('/north/summary');
	expect(target.textContent).not.toContain('Application disconnected');
});
