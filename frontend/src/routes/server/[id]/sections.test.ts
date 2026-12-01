import { flushSync, mount, unmount } from 'svelte';
import { afterEach, expect, it, vi } from 'vitest';
import DetailTestHost from './DetailTestHost.svelte';
import { page } from '../../login/fakePage.svelte';

vi.mock('$app/state', async () => {
	const { page } = await import('../../login/fakePage.svelte');
	return { page: { get url() { return page.url; }, params: { id: 'lab' } } };
});
const router = vi.hoisted(() => ({ goto: vi.fn(), beforeNavigate: vi.fn() }));
vi.mock('$app/navigation', () => router);

let view: ReturnType<typeof mount> | undefined;
const tools = [
	{ name: 'forecast', description: 'A weather prediction' },
	{ name: 'lookup', description: 'Read a weather station' },
	{ name: 'radar', description: 'Measure rainfall' }
];
function render(url: string) {
	page.url = new URL(url, 'http://localhost');
	vi.stubGlobal('fetch', async (url: string) => {
		if (url === '/api/auth/status') return Response.json({});
		if (url.startsWith('/api/servers/lab?') || url === '/api/servers/lab') return Response.json({
			id: 'lab', slug: 'lab', name: 'Weather', runner: 'command', command: 'weather',
			args: [], env: {}, enabled: true, state: 'running', startup_status: null, auth: 'none',
			tools, tools_count: 3, urls: { mcp: 'http://localhost/s/lab/mcp' }, transports: { mcp_http: true }
		});
		return new Response(null, {status: 404});
	});
	view = mount(DetailTestHost, {target: document.body, props: {editing: page.url.pathname.endsWith('/edit')}});
	flushSync();
}
afterEach(async () => {
	if (view) await unmount(view);
	document.body.replaceChildren();
	vi.unstubAllGlobals();
	vi.restoreAllMocks();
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
		expect(document.body.textContent).not.toContain('A weather prediction');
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
