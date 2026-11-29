import { flushSync, mount, unmount } from 'svelte';
import { expect, it, vi } from 'vitest';
import DirectOutcomes from './DirectOutcomes.svelte';

it('shows observed completions against attempts for the selected server', async () => {
	vi.stubGlobal('fetch', vi.fn(async (url: string) => {
		if (url.includes('/usage/outcomes?server_id=s1')) return Response.json({ hours: [], window_days: 1, history_available: true, summary: [{
			hour: '2026-11-29T12:00:00Z', tool: 'lookup', counts: { tool_error: 1, unknown: 1 },
			confirmed: 1, attempts: 2, failures: 1, p50_ms: 12, p95_ms: 12
		}], dropped: 0 });
		return Response.json({});
	}));
	const target = document.createElement('div');
	const component = mount(DirectOutcomes, { target, props: {
		servers: [{ server_id: 's1', name: 'Research', slug: 'research', tool_calls: 2,
			other_requests: 0, tools_known: 1, tools_called: 1, last_call_at: null }], days: 1
	} });
	try {
		flushSync();
		await vi.waitFor(() => expect(target.textContent).toContain('1 / 2'));
		expect(target.textContent).toContain('Tool error');
		expect(target.textContent).toContain('Unknown');
	} finally {
		await unmount(component);
		vi.unstubAllGlobals();
	}
});

it('identifies operator and health activity alongside client routes', async () => {
	const summary = ['direct', 'rest', 'group', 'verification', 'health'].map(route => ({
		hour: '2026-11-29T12:00:00Z', route, counts: { complete: 1 }, confirmed: 1, attempts: 1
	}));
	vi.stubGlobal('fetch', vi.fn(async () => Response.json({
		summary, hours: [], window_days: 1, history_available: true, dropped: 0
	})));
	const target = document.createElement('div');
	const component = mount(DirectOutcomes, { target, props: {
		servers: [{ server_id: 's1', name: 'Research', slug: 'research', tool_calls: 3,
			other_requests: 0, tools_known: 1, tools_called: 1, last_call_at: null }], days: 1
	} });
	try {
		flushSync();
		await vi.waitFor(() => expect(target.querySelectorAll('tbody tr')).toHaveLength(5));
		const cells = [...target.querySelectorAll('td')].map(cell => cell.textContent.trim());
		expect(cells).toEqual(expect.arrayContaining([
			'Direct MCP', 'REST', 'Group MCP', 'Operator verification', 'Health check'
		]));
	} finally {
		await unmount(component);
		vi.unstubAllGlobals();
	}
});
