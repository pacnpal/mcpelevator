import { flushSync, mount, unmount } from 'svelte';
import { expect, it, vi } from 'vitest';
import DirectOutcomes from './DirectOutcomes.svelte';

it('shows the selected Server’s recent incidents alongside its hourly report', async () => {
	const entry = { time: '2026-11-29T12:34:56+00:00', tool: 'lookup', category: 'unknown',
		elapsed_ms: 42, correlation_id: '17' };
	vi.stubGlobal('fetch', vi.fn(async (url: string) => {
		if (url.includes('/usage/outcomes/recent?server_id=lab')) {
			return Response.json({ failures: 0, unknown: 1, entries: [entry] });
		}
		return Response.json({ history_available: true, summary: [], hours: [], dropped: 0 });
	}));
	const target = document.createElement('div');
	const component = mount(DirectOutcomes, { target, props: {
		servers: [{ server_id: 'lab', name: 'Lab', slug: 'lab', tool_calls: 1, other_requests: 0,
			tools_known: 1, tools_called: 1, last_call_at: null }], days: 7,
	} });
	try {
		flushSync();
		await vi.waitFor(() => expect(target.textContent).toContain('0 failures'));
		expect(target.textContent).toContain('1 unknown');
		const row = target.querySelector('tbody tr');
		expect(Array.from(row!.querySelectorAll('td'), cell => cell.textContent?.trim())).toEqual([
			'2026-11-29 12:34:56', 'lookup', 'Unknown', '42 ms', '17',
		]);
	} finally {
		await unmount(component);
		vi.unstubAllGlobals();
	}
});
