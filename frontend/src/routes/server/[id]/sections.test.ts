import { flushSync, mount, unmount } from 'svelte';
import { afterEach, expect, it, vi } from 'vitest';
import DetailTestHost from './DetailTestHost.svelte';
import Detail from './+page.svelte';
import { SLOW_POLL_MS } from '#lib/startup.js';
import RouteHarness from '../../groups/RouteHarness.svelte';
import { page } from '../../login/fakePage.svelte';

vi.mock('$app/state', async () => {
	const { page } = await import('../../login/fakePage.svelte');
	return { page: { get url() { return page.url; }, get params() { return {id: page.url.pathname.split('/')[2]}; } } };
});
const router = vi.hoisted(() => ({ goto: vi.fn(), beforeNavigate: vi.fn() }));
vi.mock('$app/navigation', () => router);

let view: ReturnType<typeof mount> | undefined;
const tools = [
	{ name: 'forecast', description: 'A weather prediction' },
	{ name: 'lookup', description: 'Read a weather station' },
	{ name: 'radar', description: 'Measure rainfall' }
];
function render(
	url: string, call?: () => Promise<Response>, auth = 'none',
	fixture: {
		mcp?: string | null; runner?: string; controlEnforced?: boolean;
		owner?: string; requiresOwnerToken?: boolean | null; viewer?: () => { id: string; role: string };
		mint?: (body: { name: string; scope: string }) => Response | Promise<Response>;
		detail?: (id: string) => Response | Promise<Response> | undefined;
		recipes?: (target: string) => Response | Promise<Response>
	} = {}
) {
	page.url = new URL(url, 'http://localhost');
	vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
		if (url === '/api/tokens' && init?.method === 'POST' && fixture.mint) return fixture.mint(JSON.parse(String(init.body)));
		if (url.endsWith('/tools/forecast/call') && call) return call();
		if (url === '/api/auth/status') return Response.json({
			enforced: fixture.controlEnforced, authenticated: true,
			user: fixture.viewer?.() ?? { id: 'admin', name: 'Fixture', role: 'admin' }
		});
		if (url === '/api/shell/summary') return Response.json({});
		if (url === '/api/health') return Response.json({ status: 'ok' });
		if (url.startsWith('/api/settings/plugins/recipes?') && fixture.recipes)
			return fixture.recipes(new URL(url, 'http://localhost').searchParams.get('target')!);
		if (url === '/api/servers/lab' || url === '/api/servers/other') {
			const result = fixture.detail?.(url.split('/').at(-1)!);
			if (result) return result;
		}
		const slug = url.endsWith('/other') ? 'other' : 'lab';
		if (url.startsWith('/api/servers/lab?') || url === '/api/servers/lab' || url === '/api/servers/other') return Response.json({
			requires_owner_token: fixture.requiresOwnerToken === null ? undefined : fixture.requiresOwnerToken ?? false,
			id: slug, owner_id: fixture.owner, slug, name: url.endsWith('/other') ? 'Other lab' : 'Weather', runner: fixture.runner ?? 'command', command: 'weather',
			args: [], env: { API_KEY: '<hidden>' }, secret_env: ['API_KEY'], enabled: true, state: 'running', startup_status: null, auth,
			tools, tools_count: 3, urls: { mcp: 'mcp' in fixture ? fixture.mcp : 'http://localhost/s/' + slug + '/mcp' }, transports: { mcp_http: true }
		});
		return new Response(null, {status: 404});
	});
	view = fixture.controlEnforced === undefined
		? mount(DetailTestHost, {target: document.body, props: {editing: page.url.pathname.endsWith('/edit')}})
		: mount(RouteHarness, {target: document.body, props: {Route: Detail}});
	flushSync();
}
afterEach(async () => {
	if (view) await unmount(view);
	document.body.replaceChildren();
	vi.unstubAllGlobals();
	vi.restoreAllMocks();
	vi.useRealTimers();
	router.beforeNavigate.mockClear();
});

it('opens the Tools section directly and links to each of the other server sections', async () => {
	render('/server/lab?tab=tools');
	await vi.waitFor(() => {
		const links = [...document.querySelectorAll<HTMLAnchorElement>('nav[aria-label="Server sections"] a')];
		expect(links.map(a => a.textContent.trim())).toEqual(['Overview', 'Tools', 'Skills', 'Usage', 'Logs', 'Settings']);
		expect(links.find(a => a.getAttribute('aria-current') === 'page')?.textContent.trim()).toBe('Tools');
		expect(document.querySelector('main')?.textContent ?? document.body.textContent).toContain('Measure rainfall');
		expect(document.querySelector('h2')?.textContent).not.toBe('Configuration');
	});
});

it('filters tools by description and name without losing their policy controls', async () => {
	render('/server/lab?tab=tools');
	await vi.waitFor(() => expect(document.body.textContent).toContain('Measure rainfall'));
	const filter = document.querySelector<HTMLInputElement>('input[aria-label="Filter tools"]');
	expect(filter).toBeTruthy();
	for (const [query, expected] of [['STATION', 'lookup'], ['radar', 'radar'], ['unknown', 'No matching tools']]) {
		filter!.value = query;
		filter!.dispatchEvent(new Event('input', { bubbles: true }));
		flushSync();
		expect(document.body.textContent).toContain(expected);
		expect([...document.querySelectorAll('li:not([hidden])')].map(li => li.textContent).join(' ')).not.toContain('A weather prediction');
	}
});

it('offers the endpoint, its tool count and Copy URL on direct entry to a ready server', async () => {
	render('/server/lab?tab=tools');
	await vi.waitFor(() => expect(document.body.textContent).toContain('Weather'));
	const ready = document.querySelector('[aria-label="Ready"]');
	expect(ready?.textContent).toContain('3 tools');
	expect(ready?.textContent).toContain('http://localhost/s/lab/mcp');
	expect(ready?.textContent).toContain('Copy URL');
	expect(document.querySelector('a[href="/server/lab#connect"]')?.textContent.trim()).toBe('Connect');
	expect(document.querySelector('details summary[aria-label="More server actions"]')).toBeTruthy();
});

function leave(destination: string | null) {
	const cancel = vi.fn();
	const navigate = router.beforeNavigate.mock.lastCall![0] as (nav: {type: string; cancel: () => void; to: { url: URL } | null}) => void;
	navigate({ type: destination ? 'link' : 'leave', cancel,
		to: destination ? { url: new URL(destination, page.url.href) } : null });
	return cancel;
}

it('keeps a rejected tool-policy batch staged and drops it after confirmation', async () => {
	render('/server/lab?tab=tools');
	await vi.waitFor(() => expect(document.querySelector('[aria-label="Expose radar"]')).toBeTruthy());
	const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
	document.querySelector<HTMLButtonElement>('[aria-label="Expose radar"]')!.click();
	flushSync();
	expect(leave(null)).toHaveBeenCalledOnce();
	expect(confirm).not.toHaveBeenCalled();
	expect(leave('?tab=logs')).toHaveBeenCalledOnce();
	expect(document.body.textContent).toContain('Unsaved tool changes');
	confirm.mockReturnValue(true);
	expect(leave('?tab=logs')).not.toHaveBeenCalled();
	flushSync();
	expect(document.body.textContent).not.toContain('Unsaved tool changes');
});

it('protects edited form values and lets a reverted edit leave cleanly', async () => {
	render('/server/lab/edit');
	await vi.waitFor(() => expect(document.querySelector('#srv-name')).toBeTruthy());
	const name = document.querySelector<HTMLInputElement>('#srv-name')!;
	const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
	for (const label of ['Wind lab', 'Weather']) {
		name.value = label;
		name.dispatchEvent(new Event('input', { bubbles: true }));
		flushSync();
		const cancelled = leave('/server/lab');
		if (label === 'Wind lab') expect(cancelled).toHaveBeenCalledOnce();
		else expect(cancelled).not.toHaveBeenCalled();
	}
	expect(confirm).toHaveBeenCalledTimes(1);
});

it('keeps the playground input and pending result across a filter and tab change, scoped to the server', async () => {
	let finish!: (response: Response) => void;
	const call = vi.fn(() => new Promise<Response>(resolve => { finish = resolve; }));
	render('/server/lab?tab=tools', call);
	const row = () => [...document.querySelectorAll('li')].find(li => li.textContent.includes('A weather prediction'))!;
	const click = (label: string) => [...row().querySelectorAll('button')].find(b => b.textContent.trim() === label)!.click();
	await vi.waitFor(() => expect(row()).toBeTruthy());
	click('Try it');
	flushSync();
	const args = '{"location":"Moon"}';
	const set = (input: HTMLInputElement | HTMLTextAreaElement, value: string) => {
		input.value = value;
		input.dispatchEvent(new Event('input', {bubbles:true}));
		flushSync();
	};
	set(row().querySelector('textarea')!, args);
	click('Run tool');
	await vi.waitFor(() => expect(call).toHaveBeenCalledOnce());
	set(document.querySelector('input[type="search"]')!, 'rainfall');
	page.url = new URL('/server/lab?tab=logs',page.url.href);
	flushSync();
	finish(Response.json({content:[{type:'text',text:'Wind at 20 mph'}],is_error:false,elapsed_ms:23}));
	page.url = new URL('/server/lab?tab=tools',page.url.href);
	flushSync();
	set(document.querySelector('input[type="search"]')!, '');
	await vi.waitFor(() => expect(row().textContent).toContain('Wind at 20 mph'));
	expect(row().querySelector('textarea')?.value).toBe(args);
	page.url = new URL('/server/other?tab=tools',page.url.href);
	await vi.waitFor(() => expect(document.querySelector('h1')?.textContent.trim()).toBe('Other lab'));
	expect(row().textContent).not.toContain('Wind at 20 mph');
	expect(row().querySelector('textarea')).toBeNull();
});

it('warns when a masked secret is replaced by a new blank secret with the same name', async () => {
	render('/server/lab/edit');
	await vi.waitFor(() => expect(document.querySelector('#srv-name')).toBeTruthy());
	document.querySelector<HTMLButtonElement>('#srv-tab-env')!.click();
	flushSync();
	const input = () => document.querySelector<HTMLInputElement>('[aria-label="Environment variable value"]')!;
	expect(input().type).toBe('password');
	expect(input().value).toBe('');
	expect(leave(null)).not.toHaveBeenCalled();
	const panel = input().closest('fieldset')!;
	panel.querySelector<HTMLButtonElement>('[aria-label="Remove variable"]')!.click();
	flushSync();
	[...panel.querySelectorAll('button')].find(button => button.textContent.trim() === 'Add')!.click();
	flushSync();
	const name = panel.querySelector<HTMLInputElement>('[aria-label="Environment variable name"]')!;
	name.value = 'API_KEY';
	name.dispatchEvent(new Event('input',{bubbles:true}));
	panel.querySelector<HTMLButtonElement>('[aria-label="Make secret"]')!.click();
	flushSync();
	expect(input().type).toBe('password');
	expect(input().value).toBe('');
	expect(leave(null)).toHaveBeenCalledOnce();
});

it.each([false, true])('gives the next Server its own first reveal, respecting reduced motion %s', async reduced => {
	vi.stubGlobal('matchMedia', () => ({matches: reduced}));
	render('/server/lab?tab=tools');
	for (const id of ['lab','other']) {
		page.url = new URL('/server/' + id + '?tab=tools',page.url.href);
		await vi.waitFor(() => expect(document.querySelector('h1')?.textContent.trim()).toBe(id === 'lab' ? 'Weather' : 'Other lab'));
		const strip = document.querySelector('[aria-label="Ready"]')!;
		expect(strip).toBeTruthy();
		const doors = strip.querySelector('.ready-doors');
		expect(Boolean(doors)).toBe(!reduced);
		doors?.dispatchEvent(new Event('animationend'));
		flushSync();
		expect(strip.querySelector('.ready-doors')).toBeNull();
	}
});

it.each([
	['bearer', 'Tokens', '/tokens'],
	['oauth', 'Server auth', '/instance/server-auth#oauth-resource-server'],
	['none', 'Server auth', '/instance/server-auth#default-auth']
])('links %s connection guidance to its canonical controls', async (auth, text, destination) => {
	render('/server/lab', undefined, auth);
	await vi.waitFor(() => expect(document.querySelector('#connect')).toBeTruthy());
	const links = [...document.querySelectorAll<HTMLAnchorElement>('#connect a')];
	expect(links.find(link => link.textContent.trim() === text)?.getAttribute('href')).toBe(destination);
});

const connectPanel = () => [...document.querySelectorAll<HTMLElement>('#connect section')].find(
	section => section.querySelector('h2')?.textContent === 'Connect a client'
);
const clientTab = (label: string) => [...(connectPanel()?.querySelectorAll<HTMLButtonElement>('[role="tab"]') ?? [])]
	.find(button => button.textContent?.trim() === label);
const clientContent = () => connectPanel()!.querySelector('[role="tabpanel"]:not([hidden])')!;

it('shows the client recipes alongside the Overview endpoint and their own connection guidance', async () => {
	render('/server/lab', undefined, 'bearer');
	await vi.waitFor(() => expect(connectPanel()).toBeTruthy());

	const tabs = connectPanel()!.querySelector('[role="tablist"]')!;
	const claude = tabs.querySelector('[aria-selected="true"]');
	expect(claude?.textContent?.trim()).toBe('Claude Code');
	expect(clientContent().querySelector('pre')?.textContent).toBe(
		'claude mcp add --transport http --header "Authorization: Bearer <YOUR_TOKEN>" lab http://localhost/s/lab/mcp'
	);
	expect(connectPanel()!.textContent).toContain('Replace <YOUR_TOKEN>');
	clientTab('Claude web / mobile')!.click();
	flushSync();
	const active = clientContent();
	expect(active.querySelector('pre')?.textContent).toBe('http://localhost/s/lab/mcp');
	expect(active.textContent).toContain('needs a public HTTPS URL');
	expect(active.textContent).toContain('bearer auth not supported here');
});

it('copies the approved plugin recipe with its advertised URL and authored token field', async () => {
	const endpoint = 'https://team.example.test/gateway/s/lab/mcp';
	const writeText = vi.fn();
	vi.stubGlobal('navigator', { clipboard: { writeText } });
	render('/server/lab', undefined, 'bearer', {
		mcp: endpoint,
		recipes: target => Response.json(target === 'lab' ? [
			{ id: 'org.example/studio', config: { endpoint, credential: '<YOUR_TOKEN>' } }
		] : [])
	});
	await vi.waitFor(() => expect(clientTab('org.example/studio')).toBeTruthy());
	clientTab('org.example/studio')!.click();
	flushSync();
	const json = '{\n  "endpoint": "https://team.example.test/gateway/s/lab/mcp",\n  "credential": "<YOUR_TOKEN>"\n}';
	expect(clientContent().querySelector('pre')?.textContent).toBe(json);
	clientContent().querySelector<HTMLButtonElement>('[aria-label="Copy org.example/studio configuration"]')!.click();
	await vi.waitFor(() => {
		expect(writeText).toHaveBeenCalledWith(json);
		expect(clientContent().textContent).toContain('org.example/studio configuration copied');
	});
});

it.each([200, 503])('keeps built-in recipes usable when plugins return %i', async status => {
	const recipes = vi.fn(() => Response.json([], { status }));
	render('/server/lab', undefined, 'none', { recipes });
	await vi.waitFor(() => expect(recipes).toHaveBeenCalledWith('lab'));
	await vi.waitFor(() => expect(clientTab('VS Code')).toBeTruthy());
	clientTab('VS Code')!.click();
	flushSync();
	expect(clientContent().querySelector('pre')?.textContent).toContain('"url": "http://localhost/s/lab/mcp"');
	expect(connectPanel()!.textContent).not.toContain('<YOUR_TOKEN>');
	if (status === 503) {
		await vi.waitFor(() => expect(connectPanel()!.textContent).toContain('Plugin recipes unavailable.'));
	} else {
		expect(connectPanel()!.textContent).not.toContain('Plugin recipes unavailable.');
	}
});

it('uses client recipes for the current server when an earlier response arrives late', async () => {
	let finish!: (response: Response) => void;
	const first = new Promise<Response>(resolve => { finish = resolve; });
	const secondary = { id: 'org.example/other', config: { target: 'http://localhost/s/other/mcp' } };
	const recipes = vi.fn((target: string) => target === 'lab' ? first : Response.json([secondary]));
	render('/server/lab', undefined, 'none', { recipes });
	await vi.waitFor(() => expect(recipes).toHaveBeenCalledWith('lab'));

	page.url = new URL('/server/other', page.url.href);
	await vi.waitFor(() => expect(clientTab('org.example/other')).toBeTruthy());
	finish(Response.json([{ id: 'org.example/stale', config: { target: 'http://localhost/s/lab/mcp' } }]));
	await first;
	flushSync();
	expect(clientTab('org.example/stale')).toBeUndefined();
	expect(clientTab('org.example/other')).toBeTruthy();
});

it('gives a reason when a server has no MCP URL and offers no recipe', async () => {
	const recipes = vi.fn(() => Response.json([]));
	render('/server/lab', undefined, 'none', { mcp: null, recipes });
	await vi.waitFor(() => expect(connectPanel()?.textContent).toContain('An MCP URL is required'));
	expect(connectPanel()!.querySelector('[role="tab"]')).toBeNull();
	expect(recipes).not.toHaveBeenCalled();
});

it.each([true, false])('guides built-in bearer clients when control auth is enforced: %s', async enforced => {
	render('/server/lab', undefined, 'bearer', { runner: 'mcpelevator', controlEnforced: enforced });
	await vi.waitFor(() => expect(connectPanel()?.textContent).toContain('login token with access to the built-in server'));
	expect(connectPanel()!.textContent?.includes('or a token scoped to this server')).toBe(!enforced);
	expect(clientContent().querySelector('pre')?.textContent).toBe(
		'claude mcp add --transport http --header "Authorization: Bearer <YOUR_TOKEN>" lab http://localhost/s/lab/mcp'
	);

	clientTab('Codex')!.click();
	flushSync();
	expect(clientContent().textContent).toContain('Set MCPE_TOKEN to a login token with access to the built-in server');
	expect(clientContent().textContent?.includes('or a token scoped to this server')).toBe(!enforced);
	expect(clientContent().querySelector('pre')?.textContent).toBe(
		'codex mcp add lab --url http://localhost/s/lab/mcp --bearer-token-env-var MCPE_TOKEN'
	);

	const menu = [...document.querySelectorAll<HTMLButtonElement>('#connect button')]
		.find(button => button.textContent?.trim() === 'Add to client')!;
	menu.click();
	flushSync();
	expect(document.getElementById(menu.getAttribute('aria-controls')!)?.textContent).toContain(
		'Set MCPE_TOKEN to a login token with access to the built-in server'
	);
});

it('can retry plugin recipes in place after the initial request fails', async () => {
	let available = false;
	render('/server/lab', undefined, 'none', {
		recipes: () => available
			? Response.json([{ id: 'org.example/studio', config: { endpoint: 'http://localhost/s/lab/mcp' } }])
			: Response.json([], { status: 503 })
	});
	await vi.waitFor(() => expect(connectPanel()?.textContent).toContain('Plugin recipes unavailable.'));
	const retry = [...connectPanel()!.querySelectorAll<HTMLButtonElement>('button')]
		.find(button => button.textContent?.trim() === 'Retry plugin recipes');
	expect(retry).toBeTruthy();
	available = true;
	clientTab('VS Code')!.click();
	flushSync();
	const bytes = clientContent().querySelector('pre')?.textContent;
	retry!.focus();
	retry!.click();
	await vi.waitFor(() => {
		expect(clientTab('org.example/studio')).toBeTruthy();
		expect(document.activeElement).toBe(clientTab('VS Code'));
	});
	expect(clientContent().querySelector('pre')?.textContent).toBe(bytes);
	expect(connectPanel()!.textContent).not.toContain('Plugin recipes unavailable.');
});

it('removes revoked recipes on window focus and keeps focus on a valid client', async () => {
	let approved = true;
	const recipe = { id: 'org.example/studio', config: { endpoint: 'http://localhost/s/lab/mcp' } };
	render('/server/lab', undefined, 'none', { recipes: () => Response.json(approved ? [recipe] : []) });
	const studio = () => clientTab('org.example/studio');
	await vi.waitFor(() => expect(studio()).toBeTruthy());

	const vscode = clientTab('VS Code')!;
	vscode.click();
	flushSync();
	vscode.focus();
	const snippet = clientContent().querySelector('pre')?.textContent;
	approved = false;
	window.dispatchEvent(new Event('focus'));
	await vi.waitFor(() => expect(studio()).toBeUndefined());
	expect(document.activeElement).toBe(vscode);
	expect(clientContent().querySelector('pre')?.textContent).toBe(snippet);

	approved = true;
	window.dispatchEvent(new Event('focus'));
	await vi.waitFor(() => expect(studio()).toBeTruthy());
	studio()!.click();
	flushSync();
	clientContent().querySelector('button')!.focus();

	approved = false;
	window.dispatchEvent(new Event('focus'));
	await vi.waitFor(() => expect(studio()).toBeUndefined());
	expect(clientTab('Claude Code')!.getAttribute('aria-selected')).toBe('true');
	await vi.waitFor(() => expect(document.activeElement).toBe(clientTab('Claude Code')));
});

const mintButton = () => [...(connectPanel()?.querySelectorAll('button') ?? [])]
	.find(button => button.textContent.trim() === 'Create a token for this server');

it('mints a scoped token for an owned server and fills the current client command', async () => {
	const token = 'fixture-' + crypto.randomUUID();
	const mint = vi.fn(() => Response.json({ scope: 'lab', token }));
	render('/server/lab', undefined, 'bearer', { controlEnforced: true, owner: 'ada',
		viewer: () => ({ id: 'ada', role: 'member' }), mint });
	await vi.waitFor(() => expect(mintButton()).toBeDefined());
	mintButton()!.click();
	await vi.waitFor(() => expect(mint).toHaveBeenCalledWith({name: 'lab client', scope: 'lab'}));
	await vi.waitFor(() => expect(clientContent().querySelector('pre')?.textContent?.includes('Bearer ' + token)).toBe(true));
	expect(connectPanel()!.textContent).toContain('shown once');
});

it.each(['pending', 'revealed'])('discards a %s token when the viewer changes in the same server view', async stage => {
	const token = 'fixture-' + crypto.randomUUID();
	const response = Promise.withResolvers<Response>();
	let viewer = {id: 'admin', role: 'admin'};
	const mint = vi.fn(() => response.promise);
	render('/server/lab', undefined, 'bearer', {controlEnforced:true, viewer:()=>viewer, owner:'ada', mint});
	await vi.waitFor(() => expect(mintButton()).toBeDefined());
	mintButton()!.click();
	await vi.waitFor(() => expect(mint).toHaveBeenCalledTimes(1));
	if (stage === 'revealed') {
		response.resolve(Response.json({scope:'lab', token}));
		await vi.waitFor(() => expect(clientContent().textContent?.includes(token)).toBe(true));
	}
	viewer = {id:'ada', role:'member'};
	page.url = new URL('http://localhost/server/lab?tab=overview');
	await vi.waitFor(() => expect(document.querySelector('a[href="/users"]')).toBeNull());
	if (stage === 'pending') response.resolve(Response.json({scope:'lab', token}));
	await new Promise(resolve => setTimeout(resolve, 0));
	flushSync();
	expect(connectPanel()?.textContent?.includes(token)).toBe(false);
	expect(mintButton()).toBeDefined();
});

it('offers only approved recipes for the endpoint currently displayed after a public URL change', async () => {
	vi.useFakeTimers({toFake: ['setTimeout', 'clearTimeout']});
	const initial = 'https://gateway.example/first/s/lab/mcp';
	const saved = 'https://gateway.example/second/s/lab/mcp';
	const token = 'fixture-' + crypto.randomUUID();
	let displayed = initial;
	let published = initial;
	const recipe = () => ({id: 'example/studio', config: {resourceAddress: published, accessValue: '<YOUR_TOKEN>'}});
	render('/server/lab', undefined, 'bearer', {controlEnforced: true, get mcp() { return displayed; },
		mint: () => Response.json({scope: 'lab', token}), recipes: () => Response.json([recipe()])});
	await vi.waitFor(() => expect(clientTab('example/studio')).toBeDefined());
	mintButton()!.click();
	clientTab('example/studio')!.click();
	await vi.waitFor(() => expect(JSON.parse(clientContent().querySelector('pre')!.textContent).accessValue === token).toBe(true));
	// Another administrator saves a new public prefix. Recipe refresh wins the race with the server poll.
	published = saved;
	window.dispatchEvent(new Event('focus'));
	await vi.waitFor(() => expect(clientTab('example/studio')).toBeUndefined());
	expect(clientContent().querySelector('pre')!.textContent).toContain(initial);
	displayed = saved;
	await vi.advanceTimersByTimeAsync(SLOW_POLL_MS);
	await vi.waitFor(() => expect(clientTab('example/studio')).toBeDefined());
	clientTab('example/studio')!.click();
	flushSync();
	expect(JSON.parse(clientContent().querySelector('pre')!.textContent)).toEqual({
		resourceAddress: saved, accessValue: '<YOUR_TOKEN>'
	});
});

it('keeps the newer detail endpoint when a previous focus refresh finishes after the next poll', async () => {
	vi.useFakeTimers({toFake: ['setTimeout', 'clearTimeout']});
	let current = 'https://gateway.example/office/s/lab/mcp';
	const cleared = 'http://localhost/s/lab/mcp';
	let label = 'example/studio';
	const stale = Promise.withResolvers<Response>();
	let pending = false;
	const recipe = (url: string, id: string) => Response.json([{id, config: {targetUrl: url, authValue: '<YOUR_TOKEN>'}}]);
	const token = 'fixture-' + crypto.randomUUID();
	const recipes = vi.fn(() => pending ? stale.promise : recipe(current, label));
	render('/server/lab', undefined, 'bearer', {controlEnforced: true, get mcp() { return current; },
		mint: () => Response.json({scope: 'lab', token}), recipes});
	await vi.waitFor(() => expect(clientTab(label)).toBeDefined());
	mintButton()!.click();
	// A valid refresh of the same endpoint may still use this view's token.
	label = 'example/current';
	window.dispatchEvent(new Event('focus'));
	await vi.waitFor(() => expect(clientTab(label)).toBeDefined());
	clientTab(label)!.click();
	await vi.waitFor(() => expect(JSON.parse(clientContent().querySelector('pre')!.textContent).authValue === token).toBe(true));

	const earlier = recipe(current, 'example/earlier');
	pending = true;
	recipes.mockClear();
	window.dispatchEvent(new Event('focus'));
	await vi.waitFor(() => expect(recipes).toHaveBeenCalled());
	current = cleared;
	pending = false;
	await vi.advanceTimersByTimeAsync(SLOW_POLL_MS);
	await vi.waitFor(() => expect(connectPanel()?.textContent).not.toContain(token));
	stale.resolve(earlier);
	await stale.promise;
	await vi.advanceTimersByTimeAsync(0);
	expect(clientTab('example/earlier')).toBeUndefined();
	clientTab(label)!.click();
	flushSync();
	expect(JSON.parse(clientContent().querySelector('pre')!.textContent)).toEqual({targetUrl: cleared, authValue: '<YOUR_TOKEN>'});
});

it('fills only the authored plugin credential and leaves Codex configured through its environment', async () => {
	const token = 'fixture-' + crypto.randomUUID();
	const writeText = vi.fn();
	vi.stubGlobal('navigator', {clipboard: {writeText}});
	const endpoint = 'https://inventory.example/s/lab/mcp';
	render('/server/lab', undefined, 'bearer', {controlEnforced:true, mcp:endpoint,
		mint: () => Response.json({scope:'lab', token}), recipes: () => Response.json([
			{id:'example/studio', config:{endpoint, credential:'<YOUR_TOKEN>'}}
		])});
	await vi.waitFor(() => expect(clientTab('example/studio')).toBeDefined());
	mintButton()!.click();
	await vi.waitFor(() => expect(clientContent().textContent?.includes(token)).toBe(true));
	clientTab('example/studio')!.click();
	flushSync();
	const json = clientContent().querySelector('pre')!.textContent;
	const plugin = JSON.parse(json);
	expect(plugin.credential === token).toBe(true);
	expect(plugin.endpoint).toBe(endpoint);
	clientContent().querySelector('button')!.click();
	await vi.waitFor(() => expect(writeText.mock.calls.some(([value]) => value === json)).toBe(true));
	clientTab('Codex')!.click();
	flushSync();
	expect(clientContent().textContent).toContain('--bearer-token-env-var MCPE_TOKEN');
	expect(clientContent().textContent?.includes('export MCPE_TOKEN_lab=' + token)).toBe(true);
	clientTab('MCP URL')!.click();
	flushSync();
	expect(clientContent().querySelector('pre')?.textContent).toBe(endpoint);
});

it.each([
	['oauth', 'remote', true, 'ada', false], ['none', 'command', true, 'ada', false],
	['bearer', 'command', true, 'another', false], ['bearer', 'mcpelevator', true, 'ada', false],
	['bearer', 'mcpelevator', false, 'ada', true]
] as const)('offers the right connection method for %s on %s (enforcement %s, owner %s)', async (auth,runner,controlEnforced,owner,allowed) => {
	render('/server/lab', undefined, auth, {runner, controlEnforced, owner, viewer:()=>({id:'ada', role:'member'})});
	await vi.waitFor(() => expect(clientTab('Claude Code')).toBeDefined());
	expect(!!mintButton()).toBe(allowed);
	if (auth === 'oauth') expect(connectPanel()!.textContent).toContain('sign in with your identity provider');
});

it('forgets the revealed token when the browser parks the page for Back navigation', async () => {
	const token = 'fixture-' + crypto.randomUUID();
	render('/server/lab', undefined, 'bearer', {controlEnforced:true, mint:() => Response.json({scope:'lab', token})});
	await vi.waitFor(() => expect(mintButton()).toBeDefined());
	mintButton()!.click();
	await vi.waitFor(() => expect(clientContent().textContent?.includes(token)).toBe(true));
	window.dispatchEvent(new PageTransitionEvent('pagehide', {persisted:true}));
	flushSync();
	expect(connectPanel()?.textContent?.includes(token)).toBe(false);
});

it.each(['/server/other', '/server/lab?tab=tools'])('drops an unfinished mint after navigating to %s', async path => {
	const response = Promise.withResolvers<Response>();
	const token = 'fixture-' + crypto.randomUUID();
	const mint = vi.fn(() => response.promise);
	render('/server/lab', undefined, 'bearer', {controlEnforced:true, mint});
	await vi.waitFor(() => expect(mintButton()).toBeDefined());
	mintButton()!.click();
	mintButton()?.click();
	await vi.waitFor(() => expect(mint).toHaveBeenCalledTimes(1));
	page.url = new URL(path, 'http://localhost');
	await vi.waitFor(() => {
		if (path === '/server/other') expect(document.body.textContent).toContain('Other lab');
		else expect(connectPanel()).toBeUndefined();
	});
	response.resolve(Response.json({scope:'lab', token}));
	await new Promise(resolve => setTimeout(resolve, 0));
	page.url = new URL('http://localhost/server/lab');
	await vi.waitFor(() => {
		expect(document.querySelector('h1')?.textContent.trim()).toBe('Weather');
		expect(mintButton()).toBeDefined();
	});
	expect(connectPanel()!.textContent?.includes(token)).toBe(false);
	expect(clientContent().textContent).toContain('<YOUR_TOKEN>');
});

it('keeps placeholders when minting fails and allows the operator to retry', async () => {
	const mint = vi.fn(() => new Response(null, {status:403}));
	render('/server/lab', undefined, 'bearer', {controlEnforced:true, mint});
	await vi.waitFor(() => expect(mintButton()).toBeDefined());
	mintButton()!.click();
	await vi.waitFor(() => expect(connectPanel()?.querySelector('[role="alert"] a')?.getAttribute('href')).toBe('/tokens'));
	expect(clientContent().textContent).toContain('<YOUR_TOKEN>');
	expect(mintButton()?.disabled).toBe(false);
});

it.each([
	['ada', 'member', true, true], ['admin', 'admin', true, false],
	['admin', 'admin', false, true], ['admin', 'admin', null, false]
] as const)('respects the personal owner for %s (%s), binding %s', async (id, role, requiresOwnerToken, allowed) => {
	render('/server/lab', undefined, 'bearer', {
		controlEnforced: true, owner: 'ada', requiresOwnerToken, viewer: () => ({id, role})
	});
	await vi.waitFor(() => expect(clientTab('Claude Code')).toBeDefined());
	expect(!!mintButton()).toBe(allowed);
	if (requiresOwnerToken) expect(connectPanel()!.textContent).toContain('created by this server’s owner');
});

it.each([401, 403, 404])('removes the revealed token when a detail poll returns %i', async status => {
	vi.useFakeTimers({toFake: ['setTimeout', 'clearTimeout']});
	let pollStatus: number | undefined;
	const token = 'fixture-' + crypto.randomUUID();
	render('/server/lab', undefined, 'bearer', {
		controlEnforced: true, mint: () => Response.json({scope: 'lab', token}),
		detail: () => pollStatus ? new Response(null, {status: pollStatus}) : undefined
	});
	await vi.waitFor(() => expect(mintButton()).toBeDefined());
	mintButton()!.click();
	await vi.waitFor(() => expect(clientContent().textContent?.includes(token)).toBe(true));
	pollStatus = 503;
	await vi.advanceTimersByTimeAsync(SLOW_POLL_MS);
	expect(connectPanel()?.textContent?.includes(token)).toBe(true);
	pollStatus = status;
	await vi.advanceTimersByTimeAsync(SLOW_POLL_MS);
	expect(document.body.textContent?.includes(token)).toBe(false);
	expect(connectPanel()).toBeUndefined();
	expect(mintButton()).toBeUndefined();
});

it('keeps a newer access denial visible when an older successful detail poll arrives', async () => {
	vi.useFakeTimers({toFake: ['setTimeout', 'clearTimeout']});
	const pending = Promise.withResolvers<Response>();
	let next: Promise<Response> | Response | undefined;
	const detail = vi.fn((id: string) => id === 'lab' ? next : undefined);
	render('/server/lab', undefined, 'bearer', {controlEnforced: true, detail});
	await vi.waitFor(() => expect(mintButton()).toBeDefined());
	const earlier = await fetch('/api/servers/lab');
	next = pending.promise;
	detail.mockClear();
	await vi.advanceTimersByTimeAsync(SLOW_POLL_MS);
	expect(detail).toHaveBeenCalledWith('lab');
	page.url = new URL('http://localhost/server/other');
	await vi.waitFor(() => expect(document.querySelector('h1')?.textContent.trim()).toBe('Other lab'));
	next = new Response(null, {status: 404});
	page.url = new URL('http://localhost/server/lab');
	await vi.waitFor(() => expect(document.body.textContent).toContain('404'));
	pending.resolve(earlier);
	await vi.advanceTimersByTimeAsync(0);
	expect(connectPanel()).toBeUndefined();
	expect(mintButton()).toBeUndefined();
});
