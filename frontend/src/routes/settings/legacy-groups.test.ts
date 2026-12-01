import { createRawSnippet, flushSync, mount, unmount } from 'svelte';
import { expect, it, vi } from 'vitest';
import { page } from '../login/fakePage.svelte';
import SettingsLayout from './+layout.svelte';

const goto = vi.hoisted(() => vi.fn());
vi.mock('$app/navigation', () => ({ goto }));
vi.mock('$app/state', async () => ({ page: (await import('../login/fakePage.svelte')).page }));

it('replaces a legacy group bookmark while preserving its query and fragment', async () => {
	page.url = new URL('/settings?source=first&tab=groups&source=second#group-name', window.location.href);
	const target = document.createElement('div');
	const view = mount(SettingsLayout, { target, props: {
		children: createRawSnippet(() => ({ render: () => '<p>Settings content</p>' }))
	}});
	try {
		flushSync();
		expect(goto).toHaveBeenCalledExactlyOnceWith('/groups?source=first&source=second#group-name', { replace: true });
		expect(target.textContent).not.toContain('Settings content');
		page.url = new URL('/settings/plugin-oauth?tab=groups', window.location.href);
		flushSync();
		expect(target.textContent).toContain('Settings content');
		expect(goto).toHaveBeenCalledTimes(1);
	} finally {
		await unmount(view);
	}
});
