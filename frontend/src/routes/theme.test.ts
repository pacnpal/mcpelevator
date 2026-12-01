import { createRawSnippet, flushSync, mount, unmount } from 'svelte';
import { afterEach, expect, it, vi } from 'vitest';
import Layout from './+layout.svelte';

vi.mock('$app/state', () => ({ page: { url: new URL('http://localhost/login') } }));

let shell: ReturnType<typeof mount> | undefined;
afterEach(async () => {
	if (shell) await unmount(shell);
	document.body.replaceChildren();
	delete document.documentElement.dataset.theme;
	localStorage.clear();
	vi.unstubAllGlobals();
});

it('lets the user select a theme and return to the system preference', () => {
	vi.stubGlobal('fetch', async () => Response.json({ status: 'ok' }));
	shell = mount(Layout, {
		target: document.body,
		props: { children: createRawSnippet(() => ({ render: () => '<div></div>' })) }
	});
	flushSync();

	const menu = document.querySelector<HTMLElement>('[aria-label="User menu"]');
	expect(menu).toBeTruthy();
	menu!.click();
	const theme = document.querySelector<HTMLSelectElement>('select[aria-label="Theme"]')!;
	expect(Array.from(theme.options, (option) => option.text)).toEqual(['System', 'Light', 'Dark']);
	expect(theme.value).toBe('system');
	for (const choice of ['dark', 'light', 'system']) {
		theme.value = choice;
		theme.dispatchEvent(new Event('change', { bubbles: true }));
		expect(document.documentElement.dataset.theme).toBe(choice === 'system' ? undefined : choice);
	}
});
