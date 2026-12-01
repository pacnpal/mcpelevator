import { flushSync, mount, unmount } from 'svelte';
import { afterEach, expect, it, vi } from 'vitest';
import Dashboard from './+page.svelte';
import { page } from './login/fakePage.svelte';

vi.mock('$app/state', async () => ({ page: (await import('./login/fakePage.svelte')).page }));
vi.mock('$app/navigation', () => ({ goto: vi.fn() }));

const row = (name: string, state: string, accepts = false) => ({
	id: name, slug: name, name, runner: 'remote', state, enabled: state !== 'stopped',
	startup_status: null, auth: 'none', accepts_unauthenticated_requests: accepts,
	no_auth_when_exposed: false, transports: { mcp_http: true, rest_openapi: false },
	urls: { mcp: null, rest: null }, tools_count: 0, tool_names: []
});
let component: ReturnType<typeof mount>;
const settle = async () => { await new Promise((r) => setTimeout(r, 0)); flushSync(); };
afterEach(async () => {
	await unmount(component);
	document.body.replaceChildren();
	vi.unstubAllGlobals();
});

async function render(usage: unknown, onPatch?: (path: string, body: unknown) => Response) {
	const servers = [row('Cedar', 'running', true), row('Fern', 'running', true),
		row('Moss', 'stopped', true), row('Ash', 'running')];
	vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
		if (init?.method === 'PATCH' && onPatch) return onPatch(url, JSON.parse(String(init.body)));
		if (url === '/api/servers') return Response.json(servers);
		if (url === '/api/auth/status') return Response.json({ user: { role: 'member', id: 'me' } });
		if (url === '/api/usage?days=1') return usage === null ? new Response(null, { status: 503 }) : Response.json(usage);
		if (url === '/api/shell/summary?overview=true') return Response.json({
			token_count: 1, posture: { default_server_auth: 'bearer', control_plane_auth: 'auto',
				control_enforced: true, public_url: 'https://example.test', sso_enabled: false }
		});
		throw Error(url);
	});
	page.url = new URL('http://localhost/?q=Moss');
	component = mount(Dashboard, { target: document.body });
	await settle();
	await settle();
	return document.querySelector<HTMLElement>('[aria-label="Servers overview"]');
}

it('counts and names the entire visible fleet even when the table is filtered', async () => {
	const overview = await render({ servers: [], series: [], unhealthy_onsets: [] });
	expect(overview).not.toBeNull();
	const states = overview!.querySelector('[aria-labelledby="overview-states"]')!;
	expect(states.textContent).toMatch(/Running\s*3/);
	expect(states.textContent).toMatch(/Stopped\s*1/);
	for (const name of ['Cedar', 'Fern', 'Moss', 'Ash']) expect(states.textContent).toContain(name);
	expect(document.querySelectorAll('table[aria-label="Servers"] tbody tr')).toHaveLength(1);
});

it('reports a quiet window separately from unavailable health history', async () => {
	const overview = await render({
		servers: [], bucket_seconds: 3600, tool_calls: 0, unhealthy_onsets: [],
		series: [{ bucket: '2026-05-01T23:00:00Z', calls: 0, other: 15 }]
	});
	const chart = overview!.querySelector('[aria-labelledby="overview-calls"]')!;
	expect(chart.textContent).toContain('0 calls');
	expect(chart.textContent).toContain('No recorded unhealthy onsets');
	expect(chart.textContent).not.toContain('unavailable');
});

it('places the first recorded unhealthy onset in its actual UTC call bucket', async () => {
	const overview = await render({
		servers: [], bucket_seconds: 3600, tool_calls: 9,
		series: [
			{ bucket: '2026-05-01T23:00:00Z', calls: 7, other: 99 },
			{ bucket: '2026-05-02T00:00:00Z', calls: 2, other: 30 }
		],
		unhealthy_onsets: [{ first_at: '2026-05-02T00:00:01Z', count: 4 }]
	});
	const chart = overview!.querySelector('[aria-labelledby="overview-calls"]');
	expect(chart).not.toBeNull();
	const hours = [...chart!.querySelectorAll('tbody tr')].map(r => r.textContent);
	expect(hours[0]).toMatch(/23:00.*7/);
	expect(hours[0]).not.toContain('00:00:01');
	expect(hours[1]).toMatch(/00:00.*2.*4.*00:00:01/);
	expect(chart!.textContent).toContain('9 calls');
});

it('shows current posture and only changes the reviewed running servers after confirmation', async () => {
	const attempted: [string, unknown][] = [];
	const overview = await render(null, (url, body) => {
		attempted.push([url, body]);
		return url.includes('Cedar') ? Response.json(row('Cedar', 'running')) : Response.json({ detail: 'Policy changed' }, { status: 409 });
	});
	const security = overview!.querySelector('[aria-labelledby="overview-security"]');
	expect(security).not.toBeNull();
	expect(security!.textContent).toMatch(/Default server auth\s*Bearer/i);
	expect(security!.textContent).toMatch(/Control-plane auth\s*Required \(auto\)/i);
	expect(security!.textContent).toContain('example.test');
	expect(security!.textContent).toMatch(/Active tokens\s*1/);
	expect(security!.textContent).toMatch(/SSO\s*Off/);
	expect(security!.textContent).toContain('Cedar');
	expect(security!.textContent).toContain('Fern');
	expect(security!.textContent).not.toMatch(/Moss|Ash/);
	const click = async (text: string) => {
		const button = [...security!.querySelectorAll('button')].find(b => b.textContent.trim() === text);
		expect(button).toBeDefined();
		button!.click(); await settle();
	};
	await click('Require a token');
	await click('Cancel');
	expect(attempted).toEqual([]);
	await click('Require a token');
	await click('Confirm for 2 servers');
	expect(attempted).toEqual(['Cedar', 'Fern'].map(name => [
		'/api/servers/' + name + '?if_unprotected_running=true', { auth_provider: 'bearer' }
	]));
	expect(security!.textContent).toContain('Protected 1 of 2 servers');
	expect(security!.textContent).toContain('Fern: Policy changed');
	expect(overview!.querySelector('#overview-calls')!.parentElement!.textContent).toContain('Usage unavailable');
});
