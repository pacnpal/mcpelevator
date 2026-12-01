import { flushSync, mount, unmount } from 'svelte';
import { expect, it, vi } from 'vitest';
import { page } from '../login/fakePage.svelte';
import LegacySettings from './+page.svelte';

const goto = vi.hoisted(() => vi.fn());
vi.mock('$app/navigation', () => ({ goto }));
vi.mock('$app/state', async () => ({ page: (await import('../login/fakePage.svelte')).page }));

it.each([
	['/settings', '/tokens'],
	['/settings?tab=help#help-docs', '/help#help-docs'],
	['/settings?tab=about', '/about'],
	['/settings?tab=plugins&integration=lab%2Fwork#plugin-lab/work', '/instance/plugins?integration=lab%2Fwork#plugin-lab/work'],
	['/settings?tab=unknown&from=old', '/tokens?from=old'],
	['/settings#group-name', '/groups#group-name'],
	['/settings#user-role', '/users#user-role'],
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
	const view = mount(LegacySettings, {target});
	try {
		flushSync();
		expect(goto).toHaveBeenCalledExactlyOnceWith(destination, { replace: true });
	} finally {
		await unmount(view);
	}
});
