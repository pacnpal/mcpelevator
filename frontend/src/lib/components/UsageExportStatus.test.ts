import { flushSync, mount, unmount } from 'svelte';
import { expect, it, vi } from 'vitest';
import UsageExportStatus from './UsageExportStatus.svelte';

it('shows the current export lag and dropped hourly counts', async () => {
	vi.stubGlobal('fetch', vi.fn(async (url: string) => {
		if (url.includes('/auth/status')) {
			return Response.json({ enforced: false, authenticated: true, user: { role: 'admin' }, sso: null, csrf: null });
		}
		return Response.json({ url: 'https://observer.example/usage', has_bearer: true, lag_seconds: 18, dropped: 4 });
	}));
	const target = document.createElement('div');
	const component = mount(UsageExportStatus, { target });
	try {
		flushSync();
		await vi.waitFor(() => expect(target.textContent).toContain('18 seconds'));
		expect(target.textContent).toContain('4 dropped');
	} finally {
		await unmount(component);
		vi.unstubAllGlobals();
	}
});
