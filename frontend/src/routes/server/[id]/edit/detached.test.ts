import { mount, unmount } from 'svelte';
import { expect, it, vi } from 'vitest';
import Edit from './+page.svelte';

vi.mock('$app/state', () => ({ page: { params: { id: 'mine' } } }));
vi.mock('$app/navigation', () => ({ goto: vi.fn() }));

it('prefills a missing detached binding in the existing editor', async () => {
	const target = document.body.appendChild(document.createElement('div'));
	let updated: unknown;
	vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
		if (url === '/api/servers/mine' && init?.method === 'PATCH') {
			const { env, secret_env } = JSON.parse(String(init.body));
			updated = { env, secret_env };
			return Response.json({});
		}
		if (url.startsWith('/api/servers/mine')) return Response.json({
			id: 'mine', slug: 'east', name: 'East', runner: 'remote',
			command: 'https://example.invalid/mcp', args: [], env: {}, transports: { mcp_http: true },
			execution: 'detached', missing_bindings: ['Authorization']
		});
		return Response.json({ user: { role: 'member' } });
	});
	const edit = mount(Edit, { target });
	const button = (name: string) => [...target.querySelectorAll('button')].find(b => b.textContent?.trim() === name);
	try {
		await vi.waitFor(() => expect(target.textContent).toContain('Missing bindings: Authorization'));
		button('Headers')!.click();
		const name = target.querySelector<HTMLInputElement>('input[aria-label="Environment variable name"]');
		expect(name?.value).toBe('Authorization');
		const value = target.querySelector<HTMLInputElement>('input[aria-label="Environment variable value"]')!;
		expect(value.type).toBe('password');
		value.value = 'Bearer synthetic-fresh';
		value.dispatchEvent(new Event('input', { bubbles: true }));
		target.querySelector<HTMLButtonElement>('button[type=submit]')!.click();
		await vi.waitFor(() => expect(updated).toEqual({
			env: { Authorization: 'Bearer synthetic-fresh' }, secret_env: ['Authorization']
		}));
	} finally {
		await unmount(edit);
		target.remove();
		vi.unstubAllGlobals();
	}
});
