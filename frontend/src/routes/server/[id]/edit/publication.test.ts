import { mount, unmount } from 'svelte';
import { expect, it, vi } from 'vitest';
import Edit from './+page.svelte';
import { goto } from '$app/navigation';

vi.mock('$app/state', () => ({ page: { params: { id: 'mine' } } }));
vi.mock('$app/navigation', () => ({ goto: vi.fn() }));

it('reopens the saved input and sends its revision when publishing edits', async () => {
	const target = document.body.appendChild(document.createElement('div'));
	const id = 'org.mcpelevator/runbook-studio';
	const path = '/api/blueprints/' + id;
	vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
		if (url.startsWith('/api/servers/mine')) return Response.json({
			id: 'mine', slug: 'east', name: 'East', runner: 'publication', source: id,
			command: 'rev1', args: [], env: {}, transports: { mcp_http: true }
		});
		if (url === path + '/servers/mine') return Response.json({
			id, revision: 'rev1', input: { title: 'East' },
			inputSchema: { properties: { title: { type: 'string' } }, required: ['title'] }
		});
		const body = JSON.parse(String(init?.body ?? '{}'));
		if (url === path + '/preview' && body.edit.server_id === 'mine' && body.edit.revision === 'rev1' &&
			body.input.title === 'East desk') return Response.json({
			title: 'East desk', tools: [], resources: [], prompts: [], preview_id: 'rev2'
		});
		if (url === path + '/commit' && body.preview_id === 'rev2') return Response.json({ id: 'mine' });
		return Response.json({ user: { role: 'member' } });
	});
	const edit = mount(Edit, { target });
	const button = (name: string) => [...target.querySelectorAll('button')].find(b => b.textContent?.trim() === name);
	try {
		await vi.waitFor(() => expect(button('Preview')).toBeDefined());
		const title = [...target.querySelectorAll('textarea')].find(t => t.value === 'East')!;
		title.value = 'East desk';
		title.dispatchEvent(new Event('input', { bubbles: true }));
		button('Preview')!.click();
		await vi.waitFor(() => expect(button('Publish changes')).toBeDefined());
		button('Publish changes')!.click();
		await vi.waitFor(() => expect(goto).toHaveBeenCalledWith('/server/mine'));
	} finally {
		await unmount(edit);
		target.remove();
		vi.unstubAllGlobals();
	}
});
