import { createRawSnippet, flushSync, mount, unmount } from 'svelte';
import { expect, it, vi } from 'vitest';
import { page } from '../login/fakePage.svelte';
import SettingsLayout from './+layout.svelte';

const goto = vi.hoisted(() => vi.fn());
vi.mock('$app/navigation', () => ({ goto }));
vi.mock('$app/state', async () => ({ page: (await import('../login/fakePage.svelte')).page }));

it.each([
	['/settings', '/tokens'],
	['/settings?tab=network#allowed-hosts', '/instance/network#allowed-hosts'],
	['/settings?tab=auth#default-auth', '/instance/server-auth#default-auth'],
	['/settings?tab=runtime&from=server#idle-shutdown', '/instance/runtime?from=server#idle-shutdown'],
	['/settings?source=first&tab=groups&source=second#group-name', '/groups?source=first&source=second#group-name'],
	['/settings?tab=tokens#create-token', '/tokens#create-token'],
	['/settings?tab=users#create-user', '/users#create-user'],
	['/settings?source=first&tab=sso&source=second#scim', '/sso?source=first&source=second#scim']
])('replaces the legacy bookmark %s while preserving its query and fragment', async (bookmark, destination) => {
	goto.mockClear();
	page.url = new URL(bookmark, window.location.href);
	const target = document.createElement('div');
	const view = mount(SettingsLayout, { target, props: {
		children: createRawSnippet(() => ({ render: () => '<p>Settings content</p>' }))
	}});
	try {
		flushSync();
		expect(goto).toHaveBeenCalledExactlyOnceWith(destination, { replace: true });
		expect(target.textContent).not.toContain('Settings content');
		page.url = new URL('/settings/plugin-oauth?tab=groups', window.location.href);
		flushSync();
		expect(target.textContent).toContain('Settings content');
		expect(goto).toHaveBeenCalledTimes(1);
	} finally {
		await unmount(view);
	}
});
