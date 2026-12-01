import { mount, unmount } from 'svelte';
import { expect, it, vi } from 'vitest';
import Detail from './+page.svelte';

vi.mock('$app/state', () => ({ page: { url: new URL('http://localhost/server/lift'), params: { id: 'lift' } } }));
vi.mock('$app/navigation', () => ({ goto: vi.fn() }));

it('shows named floors on the server page and replaces them with Ready after discovery', async () => {
	vi.useFakeTimers();
	let running = false;
	let phase = 'readiness';
	vi.stubGlobal('fetch', async (url: string) => {
		if (url === '/api/auth/status') return Response.json({});
		if (url === '/api/servers/lift') return Response.json({
			id: 'lift', slug: 'lift', name: 'Fixture', runner: 'docker', enabled: true,
			state: running ? 'running' : 'starting', startup_status: running ? null : {
				phase, attempt: 1, max_attempts: 3, floors: ['bridge', 'readiness', 'ready'],
				activation_started_at: new Date().toISOString(), deadline_at: null, next_retry_at: phase === 'retry_wait' ? new Date(Date.now() + 2000).toISOString() : null,
				message: phase === 'retry_wait' ? 'bridge exited rc=0' : null
			},
			tools: [], tools_count: 0, urls: {mcp: '/s/lift/mcp'}, transports: {mcp_http: true}
		});
		return new Response(null, {status: 404});
	});
	const target = document.createElement('div');
	document.body.append(target);
	const view = mount(Detail, { target });
	try {
		await vi.waitFor(() => expect(target.querySelector('ol[aria-label="Startup floors"]')).toBeTruthy());
		const phaseLabels = [...target.querySelectorAll('strong, span')].filter(el => el.textContent?.trim() === 'Checking readiness');
		expect(phaseLabels).toHaveLength(1);
		const items = [...target.querySelectorAll('ol[aria-label="Startup floors"] li')];
		expect(items.map(el => el.textContent?.trim())).toEqual(['Bridge', '▲ Readiness', 'R']);
		expect(target.querySelector('[aria-live="polite"]')?.textContent).toContain('Checking readiness, floor 2 of 3, attempt 1 of 3');
		expect(target.textContent).toContain('Attempt 1 of 3');
		running = true;
		await vi.advanceTimersByTimeAsync(1000);
		await vi.waitFor(() => expect(target.querySelector('[aria-label="Ready"]')).toBeTruthy());
		expect(target.querySelector('ol[aria-label="Startup floors"]')).toBeNull();
		running = false;
		phase = 'retry_wait';
		await vi.advanceTimersByTimeAsync(5000);
		await vi.waitFor(() => expect(target.textContent).toContain('bridge exited rc=0'));
		expect(target.querySelector('[aria-live="polite"]')?.textContent).toBe('Fixture: Waiting to retry, attempt 1 of 3');
		expect(target.textContent).not.toContain('Attempt 1 of 3 failed');
	} finally {
		await unmount(view);
		target.remove();
		vi.unstubAllGlobals();
		vi.useRealTimers();
	}
});
