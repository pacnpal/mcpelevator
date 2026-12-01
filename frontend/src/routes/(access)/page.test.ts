import { flushSync, mount, unmount, type Component } from 'svelte';
import { afterEach, expect, it, vi } from 'vitest';
import { page } from '../login/fakePage.svelte';
import RouteHarness from './RouteHarness.svelte';
import Tokens from './tokens/+page.svelte';
import Users from './users/+page.svelte';
import Sso from './sso/+page.svelte';

vi.mock('$app/state', async () => ({page: (await import('../login/fakePage.svelte')).page}));
vi.mock('$app/navigation', () => ({goto: vi.fn(), beforeNavigate: vi.fn()}));

let application: ReturnType<typeof mount>;
const requests: string[] = [];
const settings = {
	oidc_scopes: [], oidc_allowed_tenants: [], oidc_allowed_groups: [], oidc_admin_groups: [],
	oidc_local_runner_groups: [], oidc_allowed_domains: [], oidc_redirect_uri: 'https://box/api/auth/oidc/callback',
	scim_base_url: 'https://box/scim/v2'
};

function render(
	Route: Component, path: string, role: 'member' | 'admin',
	servers = [{id: 'own', name: 'My server'}]
) {
	page.url = new URL(path, 'http://localhost');
	vi.stubGlobal('fetch', async (url: string, init: RequestInit = {}) => {
		requests.push(url);
		if (url === '/api/auth/status') return Response.json({ user: {id: 'me', role}, sso: null });
		if (url === '/api/shell/summary') return Response.json({ token_count: 0, user_count: 1 });
		if (url === '/api/servers') return Response.json(servers);
		if (url === '/api/tokens' && init.method === 'POST')
			return Response.json({ id: 'key', name: 'fixture', scope: 'own', prefix: 'prefix', token: 'one-time-fixture' });
		if (url === '/api/tokens') return Response.json([]);
		if (url === '/api/settings') return Response.json(settings);
		if (url === '/api/users') return Response.json([{id: 'lab', name: 'Ada', role: 'member', linked_issuer: 'https://id.example'}]);
		if (url === '/api/users/lab/credentials') return Response.json({token: 'one-time-login'});
		return new Response(null, {status:404});
	});
	application = mount(RouteHarness, {target: document.body, props: {Route}});
	flushSync();
}

afterEach(async () => {
	await unmount(application);
	document.body.replaceChildren();
	vi.unstubAllGlobals();
	requests.length = 0;
});

it('guides a member with no servers to Add a server in the token creation section', async () => {
	render(Tokens, '/tokens', 'member', []);
	await vi.waitFor(() => expect(document.querySelector('#create-token')).toBeTruthy());
	const creation = document.querySelector('#create-token')!;
	expect(creation.textContent).toMatch(/server you own/i);
	expect(creation.querySelector('a[href="/add"]')?.textContent.trim()).toBe('Add a server');
	expect(document.querySelector('#token-name')).toBeNull();
	expect(document.body.textContent).not.toContain('Create one above');
	expect(requests).not.toContain('/api/groups');
});

it('defaults a member’s scope to their own server and displays the minted token once', async () => {
	render(Tokens, '/tokens', 'member');
	await vi.waitFor(() => expect(document.querySelector('#create-token')).toBeTruthy());
	const scope = document.querySelector<HTMLSelectElement>('#token-scope')!;
	expect([...scope.options].map(option => [option.value, option.text])).toEqual([['own','My server']]);
	expect(scope.value).toBe('own');
	const name = document.querySelector<HTMLInputElement>('#token-name')!;
	name.value = 'fixture';
	name.dispatchEvent(new Event('input', {bubbles: true}));
	flushSync();
	name.form!.requestSubmit();
	await vi.waitFor(() => expect(document.body.textContent).toContain('one-time-fixture'));
	const done = [...document.querySelectorAll('button')].find(button => button.textContent.includes('dismiss'))!;
	done.click();
	flushSync();
	expect(document.body.textContent).not.toContain('one-time-fixture');
	expect(requests).not.toContain('/api/groups');
	expect(requests).not.toContain('/api/users');
	expect(requests).not.toContain('/api/settings');
});

it.each([[Users, '/users'], [Sso, '/sso']] as const)('gates the admin route before loading privileged data', async (Route, path) => {
	render(Route, path, 'member');
	await vi.waitFor(() => expect(document.querySelector('h1')?.textContent).toBe('Administrator access required'));
	expect(requests).not.toContain('/api/settings');
	expect(requests).not.toContain('/api/users');
});

it('keeps linked identities and login credential minting on the Users page', async () => {
	render(Users, '/users', 'admin');
	await vi.waitFor(() => expect(document.body.textContent).toContain('id.example'));
	const mint = [...document.querySelectorAll('button')].find(button => /mint login token/i.test(button.textContent))!;
	mint.click();
	await vi.waitFor(() => expect(document.body.textContent).toContain('one-time-login'));
});

it('exposes provider registration, sign-in rules and SCIM at their named sections', async () => {
	render(Sso, '/sso', 'admin');
	await vi.waitFor(() => expect(document.querySelector('#scim')?.textContent.trim()).toBe('SCIM provisioning'));
	expect(['enable', 'register', 'provider', 'sign-in', 'access-rules'].every(id => document.getElementById(id))).toBe(true);
	expect(requests).not.toContain('/api/tokens');
	expect(requests).not.toContain('/api/users');
});
