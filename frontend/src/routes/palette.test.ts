import { createRawSnippet, flushSync, mount, unmount } from 'svelte';
import { afterEach, expect, it, vi } from 'vitest';
import Layout from './+layout.svelte';

vi.mock('$app/state', () => ({ page: { url: new URL('http://localhost/') } }));
const go = vi.hoisted(() => vi.fn());
vi.mock('$app/navigation', () => ({ goto: go }));

let shell: ReturnType<typeof mount>;
const server = (id: string, name: string, enabled = true) => ({
	id, name, slug: 'mcp-' + id, enabled, state: enabled ? 'running' : 'stopped',
	urls: {mcp: 'https://edge.example/s/mcp-' + id + '/mcp'}, startup_status: null
});
let servers: ReturnType<typeof server>[];
let requests: string[];
let writes: string[];
async function render(role: 'admin' | 'member' = 'member') {
	requests = [];
	writes = [];
	servers = [server('alpha', 'Documentation'), server('beta', 'Document store', false)];
	vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
		requests.push(url);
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

it('locates runtime settings by their control names', async () => {
	await render('admin');
	key(window, 'k', {ctrlKey:true});
	searchFor('usage retention');
	expect(options().map(el => el.textContent)).toContainEqual(expect.stringContaining('Usage retention'));
	key(input()!, 'Enter');
	expect(go).toHaveBeenCalledWith('/settings?tab=runtime');
});

it('opens the named group on the group management page for an admin', async () => {
	await render('admin');
	key(window, 'k', {metaKey:true});
	searchFor('data-team');
	await vi.waitFor(() => expect(options()[0]?.textContent).toContain('data-team'));
	key(input()!, 'Enter');
	const groups = [...document.querySelectorAll<HTMLAnchorElement>('nav a')].find(a => a.textContent?.trim() === 'Groups')!;
	expect(go).toHaveBeenCalledWith(groups.getAttribute('href') + '#group-row-data-team');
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
	expect(dialog.textContent).toContain('Stop Documentation?');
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

it('copies the advertised URL for the selected workload', async () => {
	await render();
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
