import { mount, unmount } from 'svelte';
import { expect, it, vi } from 'vitest';

import { page } from '../login/fakePage.svelte';
import SettingsPage from './+page.svelte';

vi.mock('$app/state', async () => ({ page: (await import('../login/fakePage.svelte')).page }));
vi.mock('$app/navigation', () => ({ goto: vi.fn() }));

it('shows the Plugins panel through its admin Settings link', async () => {
	page.url = new URL('/settings?tab=network', window.location.href);
	const responses: Record<string, unknown> = {
		'/api/auth/status': { authenticated: true, user: { role: 'admin' } },
		'/api/settings': {
			allowed_hosts: [], oauth_allowed_subjects: [], oauth_scopes: [], oidc_scopes: [], oidc_allowed_tenants: [],
			oidc_allowed_groups: [], oidc_admin_groups: [], oidc_local_runner_groups: [],
			oidc_allowed_domains: [], oidc_redirect_uri: '', scim_base_url: '',
			idle_timeout_s: 0, usage_retention_days: 30
		},
		'/api/tokens': [], '/api/servers': [], '/api/groups': [], '/api/users': [],
		'/api/settings/plugins': [],
		'/api/settings/plugins/recovery': { recovery_mode: false, staged_upgrades: [], packages: [] }
	};
	vi.stubGlobal('fetch', async (url: string) =>
		url in responses ? Response.json(responses[url]) : new Response(null, { status: 404 })
	);
	vi.stubGlobal('scrollTo', () => {});
	const scrollIntoView = HTMLElement.prototype.scrollIntoView;
	HTMLElement.prototype.scrollIntoView = () => {};
	const target = document.createElement('div');
	document.body.append(target);
	// Simulate the router following the nav link in the rendered route.
	target.addEventListener('click', (event) => {
		if (event.target instanceof HTMLAnchorElement) {
			event.preventDefault();
			page.url = new URL(event.target.href);
		}
	});
	const component = mount(SettingsPage, { target });
	try {
		const plugins = await vi.waitFor(() => {
			const link = Array.from(target.querySelectorAll<HTMLAnchorElement>('nav a'))
				.find((link) => link.textContent?.trim() === 'Plugins');
			if (!link) throw new Error('Plugins link did not render');
			return link;
		});
		plugins.click();
		await vi.waitFor(() => expect(plugins.getAttribute('aria-current')).toBe('page'));
		await vi.waitFor(() => expect(target.textContent).toContain('No plugin packages mounted.'));
	} finally {
		await unmount(component);
		target.remove();
		HTMLElement.prototype.scrollIntoView = scrollIntoView;
		vi.unstubAllGlobals();
	}
});
