import { flushSync, mount, unmount } from 'svelte';
import { afterEach, expect, it, vi } from 'vitest';
import Activity from './+page.svelte';
import { page } from '../login/fakePage.svelte';

vi.mock('$app/state', async () => ({ page: (await import('../login/fakePage.svelte')).page }));

let component: ReturnType<typeof mount>;
const event = (cursor: number, label: string) => ({
	id: `event-${cursor}`, cursor, label, category: 'health', server_id: 'alpha',
	server_name: 'Alpha', occurred_at: '2026-12-01T10:00:00Z'
});

function render(url: string, read: (params: URLSearchParams) => unknown) {
	page.url = new URL(url, window.location.origin);
	vi.stubGlobal('fetch', async (path: string) => {
		const url = new URL(path, window.location.origin);
		if (url.pathname === '/api/auth/status') return Response.json({});
		expect(url.pathname).toBe('/api/activity');
		return Response.json(await read(url.searchParams));
	});
	component = mount(Activity, { target: document.body });
	flushSync();
}

afterEach(async () => {
	if (component) await unmount(component);
	document.body.replaceChildren();
	vi.unstubAllGlobals();
	vi.useRealTimers();
});

it('loads the bookmarked server and category and keeps both in filter links', async () => {
	render('/activity?category=health&server=alpha', params => {
		expect(params.get('server_id')).toBe('alpha');
		expect(params.get('category')).toBe('health');
		return { events: [event(7, 'Server recovered')], next_before: null };
	});
	await vi.waitFor(() => expect(document.body.textContent).toContain('Server recovered'));
	const time = document.querySelector('time')!;
	expect(time.dateTime).toBe('2026-12-01T10:00:00Z');
	expect(time.textContent).toContain('2026');
	expect(document.body.textContent).toMatch(/ago|just now|in \d/i);
	const link = [...document.querySelectorAll('a')].find(a => a.textContent.trim() === 'Lifecycle')!;
	expect(new URL(link.href).searchParams.get('server')).toBe('alpha');
	expect(new URL(link.href).searchParams.get('category')).toBe('lifecycle');
});

it('merges an incremental burst and an older page once each in cursor order', async () => {
	vi.useFakeTimers();
	render('/activity', params => {
		const before = params.get('before');
		const after = params.get('after');
		let cursors: number[];
		let next: number | null = null;
		if (after === '7' && !before) { cursors = [10, 9]; next = 9; }
		else if (after === '7' && before === '9') cursors = [8];
		else if (before === '6') cursors = [5];
		else if (!after && !before) { cursors = [7, 6]; next = 6; }
		else cursors = [];
		return { events: cursors.map(c => event(c, 'Change ' + c)), next_before: next };
	});
	await vi.waitFor(() => expect(document.body.textContent).toContain('Change 7'));
	await vi.advanceTimersByTimeAsync(5000);
	await vi.waitFor(() => expect(document.body.textContent).toContain('Change 10'));
	const older = [...document.querySelectorAll('button')].find(b => b.textContent.includes('Load older'))!;
	older.click();
	await vi.waitFor(() => expect(document.body.textContent).toContain('Change 5'));
	await vi.advanceTimersByTimeAsync(5000);
	expect([...document.querySelectorAll('li strong')].map(el => el.textContent)).toEqual(
		[10, 9, 8, 7, 6, 5].map(c => 'Change ' + c)
	);
	expect(document.body.textContent).not.toContain('Load older');
});

it('drops a displayed server when a live read reports a changed ownership scope', async () => {
	vi.useFakeTimers();
	let scope = 'first ownership';
	render('/activity', () => ({
		events: scope === 'first ownership' ? [event(3, 'Visible before transfer')] : [],
		next_before: null, scope_key: scope
	}));
	await vi.waitFor(() => expect(document.body.textContent).toContain('Visible before transfer'));
	scope = 'after transfer';
	await vi.advanceTimersByTimeAsync(5000);
	await vi.waitFor(() => expect(document.body.textContent).toContain('No activity yet'));
	expect(document.body.textContent).not.toContain('Visible before transfer');
});

it('bounds an automatic burst and pages across the trimmed boundary without gaps', async () => {
	vi.useFakeTimers();
	let newest = 50;
	let liveReads = 0;
	render('/activity', params => {
		const after = Number(params.get('after') || 0);
		const top = Math.min(newest, Number(params.get('before') || newest + 1) - 1);
		const bottom = Math.max(after + 1, top - 49);
		const events = Array.from({ length: Math.max(0, top - bottom + 1) }, (_, i) =>
			event(top - i, 'Change ' + (top - i))
		);
		if (after) liveReads++;
		return { events, next_before: bottom > after + 1 ? bottom : null, scope_key: 'same' };
	});
	const labels = () => Array.from(document.querySelectorAll('li strong'), el => el.textContent);
	await vi.waitFor(() => expect(labels()).toHaveLength(50));
	newest = 350;
	await vi.advanceTimersByTimeAsync(5000);
	await vi.waitFor(() => expect(labels()[0]).toBe('Change 350'));
	expect(labels()).toHaveLength(100);
	expect(liveReads).toBe(2);
	async function older(length: number) {
		const control = [...document.querySelectorAll('button')].find(b => b.textContent.includes('Load older'));
		expect(control).toBeDefined();
		control!.click();
		await vi.waitFor(() => expect(labels()).toHaveLength(length));
	}
	await older(150);
	newest = 352;
	await vi.advanceTimersByTimeAsync(5000);
	await vi.waitFor(() => expect(labels()[0]).toBe('Change 352'));
	expect(labels()).toHaveLength(150);
	for (const length of [200, 250, 300, 350, 352]) await older(length);
	expect(labels()).toEqual(Array.from({ length: 352 }, (_, i) => 'Change ' + (352 - i)));
	expect(document.body.textContent).not.toContain('Load older');
});
