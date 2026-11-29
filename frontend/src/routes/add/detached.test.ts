import { goto } from '$app/navigation';
import { mount, unmount } from 'svelte';
import { expect, it, vi } from 'vitest';
import Page from './+page.svelte';

vi.mock('$app/navigation', () => ({ goto: vi.fn() }));

it('shows the effective runner and required bindings before creating a detached Server', async () => {
	const target = document.body.appendChild(document.createElement('div'));
	const blueprint = 'org.example/detached-wizard';
	vi.stubGlobal('fetch', async (url: string) => {
		if (url === '/api/blueprints?publishable=true') return Response.json([
			{ id: blueprint, inputSchema: { properties: {}, required: [] } }
		]);
		if (url.endsWith('/preview')) return Response.json({
			title: 'Research', execution: 'detached', preview_id: 'review',
			detached: { runner: 'remote', command: 'https://example.invalid/mcp', required_env: ['Authorization'] },
			tools: [], resources: [], prompts: []
		});
		if (url.endsWith('/commit')) return Response.json({ id: 'owned' });
		return Response.json({});
	});
	const page = mount(Page, { target });
	const button = (name: string) => [...target.querySelectorAll('button')].find(b => b.textContent?.trim() === name);
	try {
		await vi.waitFor(() => expect(button('Detached Wizard')).toBeDefined());
		button('Detached Wizard')!.click();
		await vi.waitFor(() => expect(button('Preview')).toBeDefined());
		button('Preview')!.click();
		await vi.waitFor(() => expect(target.textContent).toContain('Detached execution'));
		expect(target.textContent).toContain('remote');
		expect(target.textContent).toContain('Authorization');
		button('Create Server')!.click();
		await vi.waitFor(() => expect(goto).toHaveBeenCalledWith('/server/owned/edit'));
	} finally {
		await unmount(page);
		target.remove();
		vi.unstubAllGlobals();
	}
});

it('imports portable JSON into a fresh Server editor', async () => {
	const target = document.body.appendChild(document.createElement('div'));
	const definition = {
		version: 1, name: 'Research', launch: {
			runner: 'remote', command: 'https://example.invalid/mcp', required_env: ['Authorization']
		}
	};
	let imported: unknown;
	vi.clearAllMocks();
	vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
		if (url === '/api/blueprints?publishable=true') return Response.json([]);
		if (url === '/api/servers/import-definition') {
			imported = JSON.parse(String(init?.body));
			return Response.json({ id: 'new-copy' });
		}
		return Response.json({});
	});
	const page = mount(Page, { target });
	const button = (name: string) => [...target.querySelectorAll('button')].find(b => b.textContent?.trim() === name);
	try {
		expect(button('Import definition')).toBeDefined();
		button('Import definition')!.click();
		await vi.waitFor(() => expect(target.querySelector('textarea')).toBeTruthy());
		const json = target.querySelector('textarea')!;
		json.value = JSON.stringify(definition);
		json.dispatchEvent(new Event('input', { bubbles: true }));
		const submit = target.querySelector<HTMLButtonElement>('button[type=submit]')!;
		await vi.waitFor(() => expect(submit.disabled).toBe(false));
		submit.click();
		await vi.waitFor(() => expect(goto).toHaveBeenCalledWith('/server/new-copy/edit'));
		expect(imported).toEqual(definition);
	} finally {
		await unmount(page);
		target.remove();
		vi.unstubAllGlobals();
	}
});
