import { flushSync, mount, unmount } from 'svelte';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { ServerSummary, StartupStatus } from '#lib/types.js';
import ServerRow from './ServerRow.svelte';

const api = vi.hoisted(() => ({
	cloneServer: vi.fn(),
	deleteServer: vi.fn(),
	disableServer: vi.fn(),
	enableServer: vi.fn(),
	retryServer: vi.fn(),
	errorMessage: vi.fn((error: unknown) => (error instanceof Error ? error.message : 'error'))
}));

vi.mock('#lib/api.js', () => api);
vi.mock('$app/navigation', () => ({ goto: vi.fn() }));

const startup: StartupStatus = {
	phase: 'setup',
	attempt: 2,
	max_attempts: 5,
	activation_started_at: new Date(Date.now() - 5000).toISOString(),
	deadline_at: new Date(Date.now() + 30_000).toISOString(),
	next_retry_at: null,
	message: 'Installing browser dependencies'
};

function summary(overrides: Partial<ServerSummary> = {}): ServerSummary {
	return {
		id: 'srv-1',
		slug: 'demo',
		name: 'Demo',
		runner: 'command',
		enabled: true,
		state: 'running',
		startup_status: null,
		transports: { mcp_http: true, rest_openapi: false },
		urls: { mcp: 'http://localhost/s/demo/mcp', rest: null },
		auth: 'none',
		last_error: null,
		pid: 123,
		port: 9000,
		tools_count: 4,
		...overrides
	};
}

let dispose: (() => void) | undefined;

function render(server: ServerSummary, onchange = vi.fn()) {
	const table = document.createElement('table');
	const target = table.createTBody();
	document.body.append(table);
	const component = mount(ServerRow, { target, props: { server, onchange } });
	flushSync();
	dispose = () => void unmount(component);
	return { target, onchange };
}

function button(target: HTMLElement, label: string): HTMLButtonElement {
	const found = [...target.querySelectorAll('button')].find(
		(el) => el.textContent?.trim() === label
	);
	if (!(found instanceof HTMLButtonElement)) throw new Error(`${label} button not found`);
	return found;
}

afterEach(() => {
	dispose?.();
	dispose = undefined;
	document.body.innerHTML = '';
	vi.clearAllMocks();
});

it('copies the full endpoint with a compact, labeled control', async () => {
	const mcp = 'https://elevator.example/s/a-long-server-slug-for-reports-and-analytics/mcp';
	const writeText = vi.fn().mockResolvedValue(undefined);
	vi.stubGlobal('navigator', Object.assign(Object.create(navigator), { clipboard: { writeText } }));
	try {
		const { target } = render(summary({ urls: { mcp, rest: null } }));
		const copy = target.querySelector<HTMLButtonElement>('button[aria-label="Copy MCP URL"]')!;
		expect(copy.textContent?.trim()).toBe('');
		copy.click();
		await vi.waitFor(() => expect(target.querySelector('[aria-live="polite"]')?.textContent).toContain('MCP URL copied'));
		expect(writeText).toHaveBeenCalledWith(mcp);
		expect(copy.textContent?.trim()).toBe('');
	} finally {
		vi.unstubAllGlobals();
	}
});

describe('ServerRow startup actions', () => {
	it('keeps startup diagnostics behind the current phase', () => {
		const now = vi.spyOn(Date, 'now').mockReturnValue(Date.parse('2026-11-01T12:00:05Z'));
		try {
			const { target } = render(summary({ state: 'starting', startup_status: {
				...startup,
				phase: 'readiness',
				floors: ['bridge', 'readiness', 'ready'],
				activation_started_at: '2026-11-01T12:00:00Z',
				deadline_at: '2026-11-01T12:00:30Z',
				message: 'Waiting for the server to answer'
			} }));
			const phase = target.querySelector('summary');
			expect(phase?.textContent ?? '').toContain('Checking readiness');
			expect(target.querySelector('details')?.open).toBe(false);
			phase!.click();
			const diagnostics = target.querySelector('details[open]');
			expect(diagnostics?.textContent).toContain('Attempt 2 of 5');
			expect(diagnostics?.textContent).toContain('5s elapsed');
			expect(diagnostics?.textContent).toContain('25s until timeout');
			expect(diagnostics?.textContent).toContain('Waiting for the server to answer');
		} finally {
			now.mockRestore();
		}
	});

	it('shows the current floor in the ordered route reported by the supervisor', () => {
		const { target } = render(summary({ state: 'starting', startup_status: {
			...startup, phase: 'bridge', floors: ['checkout', 'setup', 'bridge', 'readiness', 'health', 'ready']
		} }));
		const floors = [...target.querySelectorAll('ol[aria-label="Startup floors"] li')];
		expect(floors.map(floor => floor.getAttribute('aria-label'))).toEqual([
			'Checkout', 'Setup', 'Bridge', 'Readiness', 'Health', 'Ready'
		]);
		expect(floors.filter(floor => floor.getAttribute('aria-current') === 'step')).toEqual([floors[2]]);
		expect(floors[2].textContent).toContain('▲');
		expect(floors.at(-1)?.textContent).toContain('R');
		expect(target.textContent).toContain('floor 3 of 6');
	});

	it('shows a retry after a stable bridge exit without calling the attempt a failure', () => {
		const { target } = render(summary({ state: 'starting', startup_status: {
			...startup, phase: 'retry_wait', attempt: 1, floors: ['bridge', 'readiness', 'ready'],
			message: 'bridge exited rc=0'
		} }));
		expect(target.textContent).toContain('Waiting to retry');
		expect(target.textContent).toContain('Attempt 1 of 5');
		expect(target.textContent).not.toContain('failed');
		expect(target.textContent).toContain('bridge exited rc=0');
		expect(target.querySelector('[aria-current="step"]')).toBeNull();
		expect(target.textContent).not.toContain('floor 0');
	});

	it('shows the active phase over stale runtime state and offers Stop', async () => {
		const server = summary({
			state: 'failed',
			startup_status: startup,
			last_error: 'stale failure'
		});
		api.disableServer.mockResolvedValue(summary({ state: 'stopping' }));
		const { target, onchange } = render(server);

		expect(target.textContent).toContain('Running setup');
		expect(target.textContent).toContain('Attempt 2 of 5');
		expect(target.textContent).not.toContain('stale failure');
		button(target, 'Stop').click();

		await vi.waitFor(() => expect(onchange).toHaveBeenCalled());
		expect(api.disableServer).toHaveBeenCalledWith('srv-1');
	});

	it('makes the full terminal error available from the failed status', () => {
		const error = 'Bridge stopped before completing the readiness check';
		const { target } = render(summary({ state: 'failed', last_error: error }));
		const status = target.querySelector('summary');
		expect(status?.textContent ?? '').toContain('Failed');
		expect(status!.textContent).not.toContain(error);
		status!.click();
		expect(target.querySelector('details[open]')?.textContent).toContain(error);
	});

	it('offers Retry for an enabled terminal failure', async () => {
		const server = summary({ state: 'unhealthy', last_error: 'bridge exited' });
		api.retryServer.mockResolvedValue(summary({ state: 'starting', startup_status: startup }));
		const { target } = render(server);

		expect(target.textContent).toContain('bridge exited');
		button(target, 'Retry').click();
		await vi.waitFor(() => expect(api.retryServer).toHaveBeenCalledWith('srv-1'));
		expect(api.disableServer).not.toHaveBeenCalled();
	});
});

it.each([
	['publication', false],
	['command', true]
] as const)('offers supported actions in the %s Server menu', (runner, cloneAvailable) => {
	const { target } = render(summary({ runner }));
	target.querySelector<HTMLButtonElement>('button[aria-label="Server actions"]')!.click();
	flushSync();
	const actions = [...target.querySelectorAll('[role="menuitem"]')].map(el => el.textContent?.trim());
	expect(actions).toContain('Delete');
	expect(actions.includes('Clone')).toBe(cloneAvailable);
});
