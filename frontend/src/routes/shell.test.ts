import { createRawSnippet, flushSync, mount, unmount } from 'svelte';
import { afterEach, expect, it, vi } from 'vitest';
import Layout from './+layout.svelte';

vi.mock('$app/state', () => ({ page: { url: new URL('http://localhost/tokens') } }));

let shell: ReturnType<typeof mount> | undefined;
const initialSummary = { off_host_allowed: true, attention: 1, no_auth: 2, group_count: 2, token_count: 3, user_count: 2 };
let summary = initialSummary;
function render(role: 'admin' | 'member', enforced = true) {
	vi.stubGlobal('fetch', async (input: string) => {
		if (input === '/api/shell/summary') return Response.json(summary);
		if (input === '/api/health') return Response.json({ status: 'ok', version: 'dev' });
		if (input === '/api/auth/status') return Response.json({
			enforced, authenticated: enforced, user: { role, name: 'Taylor' }, csrf: null, sso: null
		});
		return new Response(null, { status: 404 });
	});
	shell = mount(Layout, {
		target: document.body, props: { children: createRawSnippet(() => ({ render: () => '<div></div>' })) }
	});
	flushSync();
}

afterEach(async () => {
	if (shell) await unmount(shell);
	document.body.replaceChildren();
	vi.unstubAllGlobals();
	vi.useRealTimers();
	summary = initialSummary;
});

it('offers a skip link to the main landmark before the console navigation', async () => {
	render('admin');
	await vi.waitFor(() => expect(document.querySelector('nav')).toBeTruthy());
	const skip = document.querySelector<HTMLAnchorElement>('a, button, input, select, summary, textarea, [tabindex="0"]')!;
	expect(skip.textContent.trim()).toBe('Skip to main content');
	const main = document.getElementById(skip.hash.slice(1));
	expect(main).toBe(document.querySelector('main'));
	expect(main?.getAttribute('tabindex')).toBe('-1');
});

it('gives a signed-in member working navigation to their workloads, tokens and usage', async () => {
	render('member');
	await vi.waitFor(() => {
		const links = Array.from(document.querySelectorAll<HTMLAnchorElement>('nav[aria-label="Main navigation"] a'));
		expect(links.map(a => [a.querySelector('span')?.textContent.trim(), a.getAttribute('href')])).toEqual([
			['Servers', '/'], ['Catalog', '/catalog'], ['Tokens', '/tokens'],
			['Usage', '/usage'], ['Activity', '/activity'], ['Help', '/help'], ['About', '/about']
		]);
		expect(links.find(a => a.getAttribute('aria-current') === 'page')?.textContent.trim()).toBe('Tokens 3');
	});
});

it.each([true, false])('gives the admin instance navigation with enforcement %s', async (enforced) => {
	render('admin', enforced);
	await vi.waitFor(() => {
		const nav = document.querySelector('nav[aria-label="Main navigation"]')!;
		expect(Array.from(nav.querySelectorAll('summary'), el => el.textContent.trim())).toEqual([
			'Workloads', 'Access', 'Observability', 'Instance'
		]);
		expect(nav.querySelector('a[href="/users"]')?.textContent.trim()).toBe('Users 2');
		expect(nav.querySelector('a[href="/sso"]')?.textContent.trim()).toBe('Single sign-on SSO Off');
		for (const href of ['/instance/network', '/instance/server-auth', '/instance/runtime', '/instance/plugins']) {
			expect(nav.querySelector(`a[href="${href}"]`)).toBeTruthy();
		}
	});
});

it('updates the auth warning and attention count while the operator stays on the same page', async () => {
	vi.useFakeTimers();
	render('admin');
	const posture = () => document.querySelector('[aria-label="Authentication posture"]')?.textContent;
	await vi.waitFor(() => expect(posture()).toContain('2 servers without auth'));
	expect(posture()).toContain('Control-plane auth enforced');
	expect(document.querySelector('nav a[href="/"]')?.textContent).toContain('1 needs attention');

	summary = { ...initialSummary, off_host_allowed: false, attention: 0 };
	await vi.advanceTimersByTimeAsync(5000);
	flushSync();
	expect(posture()).toContain('No off-host access configured');
	expect(document.querySelector('nav a[href="/"]')?.textContent.trim()).toBe('Servers');
});

it('links the Groups count in Workloads to the Groups page', async () => {
	render('admin');
	const link = () => document.querySelector('nav[aria-label="Main navigation"] a[href="/groups"]');
	await vi.waitFor(() => expect(link()?.textContent?.replace(/\s+/g, ' ').trim()).toBe('Groups 2'));
});
