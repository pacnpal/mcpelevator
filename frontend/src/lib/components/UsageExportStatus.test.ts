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

it('refreshes health without replacing an edited URL and stops polling on unmount', async () => {
	vi.useFakeTimers();
	let reads = 0;
	const fetchMock = vi.fn(async (url: string) => {
		if (url.includes('/auth/status')) {
			return Response.json({ enforced: false, authenticated: true, user: { role: 'admin' }, sso: null, csrf: null });
		}
		reads += 1;
		return Response.json({
			url: 'https://observer.example/usage',
			has_bearer: false,
			lag_seconds: reads === 1 ? null : 27,
			dropped: reads === 1 ? 0 : 3
		});
	});
	vi.stubGlobal('fetch', fetchMock);
	const target = document.createElement('div');
	const component = mount(UsageExportStatus, { target });
	let mounted = true;
	try {
		flushSync();
		await vi.advanceTimersByTimeAsync(0);
		flushSync();
		expect(reads).toBe(1);
		const input = target.querySelector('input[type="url"]') as HTMLInputElement;
		input.value = 'https://draft.example/usage';
		input.dispatchEvent(new Event('input', { bubbles: true }));
		flushSync();

		await vi.advanceTimersByTimeAsync(5000);
		flushSync();
		expect(reads).toBe(2);
		expect(target.textContent).toContain('27 seconds lag');
		expect(target.textContent).toContain('3 dropped');
		expect(input.value).toBe('https://draft.example/usage');

		await unmount(component);
		mounted = false;
		await vi.advanceTimersByTimeAsync(10_000);
		expect(reads).toBe(2);
	} finally {
		if (mounted) await unmount(component);
		vi.useRealTimers();
		vi.unstubAllGlobals();
	}
});
