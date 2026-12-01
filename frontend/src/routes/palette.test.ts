import { createRawSnippet, flushSync, mount, unmount } from 'svelte';
import { afterEach, expect, it, vi } from 'vitest';
import Layout from './+layout.svelte';

vi.mock('$app/state', () => ({ page: { url: new URL('http://localhost/') } }));
const go = vi.hoisted(() => vi.fn());
vi.mock('$app/navigation', () => ({ goto: go }));

let shell: ReturnType<typeof mount>;
const server = (
	id: string,
	name: string,
	enabled = true,
	urls: {mcp: string | null; rest: string | null} = {mcp: 'https://edge.example/s/mcp-' + id + '/mcp', rest: null}
) => ({
	id, name, slug: 'mcp-' + id, enabled, state: enabled ? 'running' : 'stopped',
	urls, startup_status: null, can_start: !enabled
});
let servers: ReturnType<typeof server>[];
let requests: string[];
let writes: string[];
async function render(role: 'admin' | 'member' = 'member', intercept?: (url: string, init?: RequestInit) => Promise<Response> | undefined) {
	requests = [];
	writes = [];
	servers = [server('alpha', 'Documentation'), server('beta', 'Document store', false)];
	vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
		requests.push(url);
		const response = intercept?.(url, init);
		if (response) return response;
		if (url === '/api/auth/status') return Response.json({authenticated: true, enforced: true, user: {id: 'u', name: 'Sam', role}});
		if (init?.method === 'POST') {
			writes.push(url);
			return Response.json(server('alpha', 'Documentation', !url.endsWith('/disable')));
		}
		if (url === '/api/servers') return Response.json(servers);
		if (url === '/api/groups') return Response.json([{name:'data-team',members:'*',url:'/g/data-team/mcp'}]);
		if (url === '/api/health') return Response.json({status: 'ok'});
		if (url === '/api/shell/summary') return Response.json({attention: 0});
		return Response.json([]);
	});
	shell = mount(Layout, {target: document.body, props: {
		children: createRawSnippet(() => ({render: () => '<div><input type="search" aria-label="Page search"><textarea></textarea></div>'}))
	}});
	await vi.waitFor(() => expect(document.querySelector('header [aria-label="Jump to page"]')).toBeTruthy());
}

afterEach(async () => {
	await unmount(shell);
	document.body.replaceChildren();
	vi.unstubAllGlobals();
	vi.useRealTimers();
	go.mockReset();
});

function key(target: EventTarget, key: string, options: KeyboardEventInit = {}) {
	target.dispatchEvent(new KeyboardEvent('keydown', {key, bubbles: true, cancelable: true, ...options}));
	flushSync();
}
const input = () => document.querySelector<HTMLInputElement>('dialog[open] input[role="combobox"]');
const pageSearch = () => document.querySelector<HTMLInputElement>('[aria-label="Page search"]')!;

it('opens command search with Control-K and returns focus to the caller on Escape', async () => {
	await render();
	pageSearch().focus();
	key(pageSearch(), 'k', {ctrlKey: true});
	expect(input()).toBeTruthy();
	expect(document.activeElement).toBe(input());
	key(input()!, 'Escape');
	expect(document.querySelector('dialog[open]')).toBeNull();
	expect(document.activeElement).toBe(pageSearch());
});

function searchFor(query: string) {
	const box = input()!;
	box.value = query;
	box.dispatchEvent(new Event('input', {bubbles:true}));
	flushSync();
}
const options = () => [...document.querySelectorAll<HTMLElement>('dialog[open] [role="option"]')];

it('finds scoped servers by slug or display name and opens the keyboard selection', async () => {
	await render();
	key(window, 'k', {metaKey:true});
	searchFor('mcp-beta');
	await vi.waitFor(() => expect(options().map(el => el.textContent)).toContainEqual(expect.stringContaining('Document store')));
	searchFor('Docum');
	key(input()!, 'ArrowDown');
	const selected = document.getElementById(input()!.getAttribute('aria-activedescendant')!);
	expect(selected?.textContent).toContain('Document store');
	key(input()!, 'Enter');
	expect(go).toHaveBeenCalledWith('/server/beta');
	expect(requests).not.toContain('/api/groups');
});

it('focuses page search with slash while leaving typed slashes alone', async () => {
	await render();
	const editor = document.querySelector('textarea')!;
	editor.focus();
	key(editor, '/');
	expect(document.activeElement).toBe(editor);
	editor.blur();
	key(window, '/');
	expect(document.activeElement).toBe(pageSearch());
});

it('offers the same pages as the sidebar and withholds admin settings for members', async () => {
	await render();
	document.querySelector<HTMLButtonElement>('header [aria-label="Jump to page"]')!.click();
	flushSync();
	for (const link of document.querySelectorAll('nav[aria-label="Main navigation"] a')) {
		const name = link.querySelector('span')!.textContent!;
		searchFor(name);
		expect(options().some(el => el.textContent?.includes(name)), name).toBe(true);
	}
	searchFor('Single sign-on');
	expect(options()).toHaveLength(0);
	searchFor('Add server');
	key(input()!, 'Enter');
	expect(go).toHaveBeenCalledWith('/add');
});

it.each(['member', 'admin'] as const)('opens the Theme chooser from keyboard search for a %s', async role => {
	await render(role);
	key(window, 'k', {ctrlKey: true});
	searchFor('Theme');
	expect(options()).toHaveLength(1);
	key(input()!, 'Enter');
	const chooser = document.querySelector<HTMLSelectElement>('details[open] select[aria-label="Theme"]')!;
	await vi.waitFor(() => expect(document.activeElement).toBe(chooser));
	chooser.value = 'dark';
	chooser.dispatchEvent(new Event('change', {bubbles: true}));
	expect(localStorage.getItem('mcpe-theme')).toBe('dark');
	key(chooser, 'Escape');
	expect(document.activeElement?.getAttribute('aria-label')).toBe('User menu');
	localStorage.removeItem('mcpe-theme');
	delete document.documentElement.dataset.theme;
});

it('locates runtime settings by their control names', async () => {
	await render('admin');
	key(window, 'k', {ctrlKey:true});
	searchFor('usage retention');
	expect(options().map(el => el.textContent)).toContainEqual(expect.stringContaining('Usage retention'));
	key(input()!, 'Enter');
	expect(go).toHaveBeenCalledWith('/instance/runtime#usage-retention');
});

it('finds the public base URL control on the Network page', async () => {
	await render('admin');
	key(window, 'k', {ctrlKey:true});
	searchFor('public base url');
	expect(options()).toHaveLength(1);
	key(input()!, 'Enter');
	expect(go).toHaveBeenCalledWith('/instance/network#public-base-url');
});

it('opens the named group on the group management page for an admin', async () => {
	await render('admin');
	key(window, 'k', {metaKey:true});
	searchFor('data-team');
	await vi.waitFor(() => expect(options()[0]?.textContent).toContain('data-team'));
	key(input()!, 'Enter');
	expect(go).toHaveBeenCalledWith('/groups#group-row-data-team');
});

it('offers Start only for servers the current viewer can enable', async () => {
	await render('member', url => {
		if (url !== '/api/servers') return;
		return Promise.resolve(Response.json([
			{...server('allowed', 'Allowed', false), can_start: true},
			{...server('restricted', 'Restricted', false), can_start: false},
			{...server('unknown', 'Unknown', false), can_start: undefined}
		]));
	});
	key(window, 'k', {ctrlKey:true});
	searchFor('Start');
	await vi.waitFor(() => expect(options().map(el => el.querySelector('strong')?.textContent))
		.toEqual(['Start Allowed']));
});

it('requires confirmation to stop a running server and offers no Start on that server', async () => {
	await render();
	key(window, 'k', {ctrlKey:true});
	searchFor('Stop Documentation');
	await vi.waitFor(() => expect(options()).toHaveLength(1));
	searchFor('Start Documentation');
	expect(options().filter(el => el.textContent?.trim().startsWith('Start '))).toHaveLength(0);
	searchFor('Stop Documentation');
	key(input()!, 'Enter');
	expect(writes).toEqual([]);
	const dialog = document.querySelector('dialog[open]')!;
	await vi.waitFor(() => expect(document.activeElement?.textContent?.trim()).toBe('Cancel'));
	const name = document.getElementById(dialog.getAttribute('aria-labelledby') ?? '')?.textContent
		?? dialog.getAttribute('aria-label');
	expect(name).toBe('Stop Documentation?');
	const stop = [...dialog.querySelectorAll('button')].find(b => b.textContent?.trim() === 'Stop')!;
	stop.click();
	await vi.waitFor(() => expect(writes).toEqual(['/api/servers/alpha/disable']));
	expect(document.querySelector('dialog[open]')).toBeNull();
});

it('lets the operator cancel or confirm a restart of an enabled server', async () => {
	await render();
	key(window, 'k', {ctrlKey:true});
	searchFor('restart documentation');
	await vi.waitFor(() => expect(options()).toHaveLength(1));
	key(input()!, 'Enter');
	await vi.waitFor(() => expect(document.activeElement?.textContent).toBe('Cancel'));
	(document.activeElement as HTMLButtonElement).click();
	flushSync();
	expect(writes).toEqual([]);
	key(input()!, 'Enter');
	const button = [...document.querySelectorAll('dialog[open] button')].find(b => b.textContent?.trim() === 'Restart')!;
	(button as HTMLButtonElement).click();
	await vi.waitFor(() => expect(writes).toEqual(['/api/servers/alpha/restart']));
});

it('prefers the advertised MCP URL for a workload that also exposes REST', async () => {
	await render();
	servers = [server('beta', 'Document store', true, {
		mcp: 'https://edge.example/s/mcp-beta/mcp', rest: '/s/mcp-beta/rest'
	})];
	const writeText = vi.fn().mockResolvedValue(undefined);
	vi.stubGlobal('navigator', {platform:'', clipboard:{writeText}});
	key(window, 'k', {ctrlKey:true});
	searchFor('copy url mcp-beta');
	await vi.waitFor(() => expect(options()).toHaveLength(1));
	key(input()!, 'Enter');
	await vi.waitFor(() => expect(writeText).toHaveBeenCalledWith('https://edge.example/s/mcp-beta/mcp'));
	expect(writes).toEqual([]);
});

it('withdraws a pending stop when polling shows the server was disabled elsewhere', async () => {
	await render();
	vi.useFakeTimers();
	key(window, 'k', {ctrlKey:true});
	searchFor('stop documentation');
	await vi.waitFor(() => expect(options()).toHaveLength(1));
	key(input()!, 'Enter');
	await vi.waitFor(() => expect(document.activeElement?.textContent).toBe('Cancel'));
	servers = [server('alpha', 'Documentation', false)];
	await vi.advanceTimersByTimeAsync(5000);
	flushSync();
	expect(document.querySelector('dialog[open]')?.textContent).not.toContain('Stop Documentation?');
	searchFor('start documentation');
	expect(options()).toHaveLength(1);
	expect(writes).toEqual([]);
});

it('runs the advertised result shortcut within the open palette', async () => {
	await render();
	key(window, 'k', {ctrlKey:true});
	searchFor('Docum');
	await vi.waitFor(() => expect(options()[1]?.textContent).toContain('Document store'));
	expect(options()[1].getAttribute('aria-keyshortcuts')).toBe('Alt+2');
	key(input()!, '2', {altKey:true, code:'Digit2'});
	expect(go).toHaveBeenCalledWith('/server/beta');
});

it('copies the advertised REST URL when a server only exposes REST', async () => {
	await render();
	servers = [server('rest', 'REST fixture', true, {mcp: null, rest: '/s/rest/openapi.json'})];
	const writeText = vi.fn().mockResolvedValue(undefined);
	vi.stubGlobal('navigator', {platform: '', clipboard: {writeText}});
	key(window, 'k', {ctrlKey: true});
	searchFor('copy url REST fixture');
	await vi.waitFor(() => expect(options()).toHaveLength(1));
	key(input()!, 'Enter');
	await vi.waitFor(() => expect(writeText).toHaveBeenCalledWith('/s/rest/openapi.json'));
});

it('keeps server actions current while a group request stalls and drops the dismissed group response', async () => {
	const group = Promise.withResolvers<Response>();
	let groupSignal: AbortSignal | null | undefined;
	await render('admin', (url, init) => {
		if (url === '/api/groups' && !groupSignal) {
			groupSignal = init?.signal;
			return group.promise;
		}
	});
	vi.useFakeTimers();
	key(window, 'k', {ctrlKey: true});
	searchFor('stop documentation');
	await vi.waitFor(() => expect(options()).toHaveLength(1));
	key(input()!, 'Enter');
	expect(document.querySelector('dialog[open] h2')?.textContent).toBe('Stop Documentation?');
	servers = [server('alpha', 'Documentation', false)];
	await vi.advanceTimersByTimeAsync(5000);
	searchFor('start documentation');
	expect(options()).toHaveLength(1);
	key(input()!, 'Escape');
	expect(groupSignal?.aborted).toBe(true);
	key(window, 'k', {ctrlKey: true});
	searchFor('data-team');
	await vi.waitFor(() => expect(options()).toHaveLength(2));
	group.resolve(Response.json([{name: 'old-team', members: '*', url: '/g/old-team/mcp'}]));
	await vi.advanceTimersByTimeAsync(1);
	expect(options()).toHaveLength(2);
	searchFor('old-team');
	expect(options()).toHaveLength(0);
});

it('can escape an unfinished clipboard write and use the reopened search after it completes', async () => {
	await render();
	const copy = Promise.withResolvers<void>();
	const writeText = vi.fn(() => copy.promise);
	vi.stubGlobal('navigator', {platform: '', clipboard: {writeText}});
	pageSearch().focus();
	key(pageSearch(), 'k', {ctrlKey: true});
	searchFor('copy url mcp-beta');
	await vi.waitFor(() => expect(options()).toHaveLength(1));
	key(input()!, 'Enter');
	key(input()!, 'Enter');
	expect(writeText).toHaveBeenCalledTimes(1);
	key(input()!, 'Escape');
	expect(document.querySelector('dialog[open]')).toBeNull();
	expect(document.activeElement).toBe(pageSearch());
	key(pageSearch(), 'k', {ctrlKey: true});
	searchFor('Catalog');
	copy.resolve();
	await vi.waitFor(() => expect(document.body.textContent).toContain('Endpoint URL copied'));
	expect(document.activeElement).toBe(input());
	expect(input()?.value).toBe('Catalog');
	key(input()!, 'Enter');
	expect(go).toHaveBeenCalledWith('/catalog');
});

it('allows native cancel during Start and keeps a later search open when the single request succeeds', async () => {
	const start = Promise.withResolvers<Response>();
	const dispatches: string[] = [];
	await render('member', (url, init) => {
		if (init?.method === 'POST') {
			dispatches.push(url);
			return start.promise;
		}
	});
	pageSearch().focus();
	key(pageSearch(), 'k', {ctrlKey: true});
	searchFor('start mcp-beta');
	await vi.waitFor(() => expect(options()).toHaveLength(1));
	key(input()!, 'Enter');
	const dialog = document.querySelector<HTMLDialogElement>('dialog[open]')!;
	const button = [...dialog.querySelectorAll('button')].find(b => b.textContent?.trim() === 'Start')!;
	button.click();
	button.click();
	await vi.waitFor(() => expect(dispatches).toEqual(['/api/servers/beta/enable']));
	if (dialog.dispatchEvent(new Event('cancel', {cancelable: true}))) dialog.close();
	flushSync();
	expect(dialog.open).toBe(false);
	expect(document.activeElement).toBe(pageSearch());
	key(pageSearch(), 'k', {ctrlKey: true});
	searchFor('start mcp-beta');
	await vi.waitFor(() => expect(options()[0]?.getAttribute('aria-disabled')).toBe('true'));
	start.resolve(Response.json(server('beta', 'Document store')));
	await vi.waitFor(() => expect(options()[0]?.getAttribute('aria-disabled')).toBe('false'));
	expect(input()?.value).toBe('start mcp-beta');
	expect(document.activeElement).toBe(input());
	searchFor('Catalog');
	key(input()!, 'Enter');
	expect(go).toHaveBeenCalledWith('/catalog');
});

it('reports a failed restart after Escape without replacing the new search or repeating the restart', async () => {
	const restart = Promise.withResolvers<Response>();
	const dispatches: string[] = [];
	await render('member', (url, init) => {
		if (init?.method === 'POST') {
			dispatches.push(url);
			return restart.promise;
		}
	});
	pageSearch().focus();
	key(pageSearch(), 'k', {ctrlKey: true});
	searchFor('restart documentation');
	await vi.waitFor(() => expect(options()).toHaveLength(1));
	key(input()!, 'Enter');
	const button = [...document.querySelectorAll<HTMLButtonElement>('dialog[open] button')].find(b => b.textContent?.trim() === 'Restart')!;
	button.click();
	await vi.waitFor(() => expect(dispatches).toEqual(['/api/servers/alpha/restart']));
	key(window, 'Escape');
	expect(document.activeElement).toBe(pageSearch());
	key(pageSearch(), 'k', {ctrlKey: true});
	searchFor('restart documentation');
	await vi.waitFor(() => expect(options()).toHaveLength(1));
	key(input()!, 'Enter');
	expect(input()).toBeTruthy();
	searchFor('Catalog');
	restart.resolve(Response.json({detail: 'Restart rejected by fixture'}, {status: 409}));
	await vi.waitFor(() => expect(document.querySelector('[role="alert"]')?.textContent).toContain('Restart rejected by fixture'));
	expect(input()?.value).toBe('Catalog');
	expect(document.activeElement).toBe(input());
	expect(dispatches).toEqual(['/api/servers/alpha/restart']);
});

it('reports a clipboard rejection without running the fallback in a later dialog', async () => {
	await render();
	const copy = Promise.withResolvers<void>();
	vi.stubGlobal('navigator', {platform: '', clipboard: {writeText: () => copy.promise}});
	key(window, 'k', {ctrlKey: true});
	searchFor('copy url mcp-beta');
	await vi.waitFor(() => expect(options()).toHaveLength(1));
	key(input()!, 'Enter');
	key(input()!, 'Escape');
	key(window, 'k', {ctrlKey: true});
	searchFor('Catalog');
	const select = vi.spyOn(HTMLTextAreaElement.prototype, 'select');
	try {
		copy.reject(new Error('Clipboard permission denied'));
		await vi.waitFor(() => expect(document.querySelector('[role="alert"]')?.textContent).toContain('Could not copy'));
		expect(select).not.toHaveBeenCalled();
		expect(document.activeElement).toBe(input());
	} finally {
		select.mockRestore();
	}
});
