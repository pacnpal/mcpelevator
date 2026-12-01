import { flushSync, mount, unmount } from 'svelte';
import { afterEach, expect, it, vi } from 'vitest';
import Home from './OverviewTestShell.svelte';
import { page } from './login/fakePage.svelte';

vi.mock('$app/state', async () => ({ page: (await import('./login/fakePage.svelte')).page }));
vi.mock('$app/navigation', () => ({ goto: vi.fn(), beforeNavigate: vi.fn() }));

let component: ReturnType<typeof mount> | undefined;
const heading = () => [...document.querySelectorAll('main h2')].find(h => h.textContent === 'Get your first client connected');
const row = (state: string, mcp = true) => ({
	id: 'lab', name: 'Lab', slug: 'lab', runner: 'command', enabled: state !== 'stopped', state,
	startup_status: null, auth: 'none', transports: { mcp_http: mcp, rest_openapi: !mcp },
	urls: { mcp: mcp ? 'https://example.test/s/lab/mcp' : null, rest: mcp ? null : '/s/lab/rest' }, tools_count: 0
});
async function visit(state?: string, eligible = true, role = 'admin', mcp = true) {
	if (component) await unmount(component);
	page.url = new URL('http://localhost/');
	vi.stubGlobal('fetch', async (url: string) => {
		if (url === '/api/auth/status') return Response.json({ enforced: false, authenticated: false, user: { id: 'me', role } });
		if (url === '/api/shell/summary') return Response.json(eligible ? {
			first_client_setup: { server_id: state ? 'lab' : null, started: state === 'running' }
		} : {});
		if (url === '/api/servers') return Response.json(state ? [row(state, mcp)] : []);
		if (url === '/api/usage?days=1') return Response.json({ servers: [], series: [], unhealthy_onsets: [], tool_calls: 0 });
		return new Response(null, { status: 404 });
	});
	component = mount(Home, { target: document.body });
	await vi.waitFor(() => expect(document.querySelector('main h1')?.textContent.trim()).toBe('Servers'));
	flushSync();
}
afterEach(async () => {
	if (component) await unmount(component);
	component = undefined;
	document.body.replaceChildren();
	localStorage.clear();
	vi.unstubAllGlobals();
});

it('offers five steps and the add-server action on a fresh install', async () => {
	await visit();
	expect(heading()).toBeDefined();
	const section = heading()!.closest('section')!;
	const items = [...section.querySelectorAll('li')];
	const steps = ['Add a server', 'Start it', 'Copy its URL', 'Connect a client', 'Protect it with a token'];
	expect(items).toHaveLength(steps.length);
	steps.forEach((step, index) => expect(items[index].textContent).toContain(step));
	expect(section.querySelector('li[aria-current="step"] a')?.getAttribute('href')).toBe('/add');
	expect(section.textContent).toContain('0 of 5');
	expect(document.querySelector('[aria-label="Servers overview"]')).toBeNull();
});


it('expands start then copy from the current Server state and shows matching navigation progress', async () => {
	await visit('stopped');
	const current = () => heading()!.closest('section')!.querySelector('li[aria-current="step"]')!;
	const nav = () => document.querySelector('nav a[href="/"]')!.textContent;
	expect(current().querySelector('button')?.textContent.trim()).toBe('Start');
	expect(nav()).toContain('Setup 1 of 5');
	await visit('running');
	expect(current().textContent).toContain('https://example.test/s/lab/mcp');
	expect(nav()).toContain('Setup 2 of 5');
	expect([...document.querySelectorAll('main button')].some(b => b.textContent.trim() === 'Export all')).toBe(true);
});


it('copies the actual endpoint and reopens the client panel at the saved step', async () => {
	await visit('running');
	const writeText = vi.fn().mockResolvedValue(undefined);
	vi.stubGlobal('navigator', { platform: navigator.platform, clipboard: { writeText } });
	heading()!.closest('section')!.querySelector<HTMLButtonElement>('button[aria-label="Copy MCP URL"]')!.click();
	await vi.waitFor(() => expect(writeText).toHaveBeenCalledWith('https://example.test/s/lab/mcp'));
	await vi.waitFor(() => expect(document.querySelector('main [role="tablist"][aria-label="Clients"]')).not.toBeNull());
	await visit('running');
	expect(document.querySelector('main [role="tablist"][aria-label="Clients"]')).not.toBeNull();
	expect(document.querySelector('nav a[href="/"]')!.textContent).toContain('Setup 3 of 5');
});


it('keeps a route to enable MCP when a REST-only server reaches the connect step', async () => {
	await visit('running', true, 'admin', false);
	const step = () => heading()!.closest('section')!.querySelector('li[aria-current="step"]')!;
	const mark = [...step().querySelectorAll('button')].find(button => button.textContent.trim() === 'Mark done');
	mark!.click();
	flushSync();
	expect(step().textContent).toContain('Connect a client');
	expect(step().querySelector('a')?.getAttribute('href')).toBe('/server/lab/edit');
});

it('lets the operator mark off-host steps done and keeps completed setup away on reload', async () => {
	await visit('running');
	async function mark() {
		const button = [...(heading()?.closest('section')?.querySelectorAll<HTMLButtonElement>('li[aria-current="step"] button') ?? [])].find(b => b.textContent.trim() === 'Mark done');
		expect(button?.textContent.trim()).toBe('Mark done');
		button!.click();
		flushSync();
	}
	await mark();
	expect(document.querySelector('main [role="tablist"]')).not.toBeNull();
	await mark();
	expect(heading()!.closest('section')!.querySelector('li[aria-current="step"]')?.textContent).toContain('Protect it with a token');
	await mark();
	expect(heading()).toBeUndefined();
	await visit('running');
	expect(heading()).toBeUndefined();
	expect(document.querySelector('[aria-label="Servers overview"]')).not.toBeNull();
	expect(document.querySelector('nav a[href="/"]')!.textContent).not.toContain('Setup');
});


it('hides setup for this browser and restores the scoped overview', async () => {
	await visit();
	const hide = [...heading()!.closest('section')!.querySelectorAll('button')].find(b => b.textContent.trim() === 'Hide checklist');
	expect(hide).toBeDefined();
	hide!.click();
	flushSync();
	expect(heading()).toBeUndefined();
	await visit();
	expect(heading()).toBeUndefined();
	expect(document.querySelector('[aria-label="Servers overview"]')).not.toBeNull();
	localStorage.clear();
	await visit();
	expect(heading()).toBeDefined();
});


it.each([
	['admin', false], ['member', false], ['member', true]
])('keeps the overview for role %s with setup eligibility %s', async (role, eligible) => {
	await visit('running', Boolean(eligible), String(role));
	expect(heading()).toBeUndefined();
	expect(document.querySelector('[aria-label="Servers overview"]')).not.toBeNull();
	expect(document.querySelector('nav a[href="/"]')!.textContent).not.toContain('Setup');
});
