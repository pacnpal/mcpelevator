import { mount, unmount } from 'svelte';
import { afterEach, expect, it, vi } from 'vitest';
import Edit from './+page.svelte';
import { goto } from '$app/navigation';

vi.mock('$app/state', () => ({ page: { params: { id: 'mine' } } }));
vi.mock('$app/navigation', () => ({ goto: vi.fn() }));

const id = 'example/notes';
const schema = { properties: { title: { type: 'string' } }, required: ['title'] };
const target = document.body;
const button = (name: string) => [...target.querySelectorAll('button')].find(b => b.textContent?.trim() === name);
let view: ReturnType<typeof mount>;

function openEditor() {
	vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
		if (url.startsWith('/api/servers/mine')) return Response.json({
			id: 'mine', slug: 'east', name: 'East', runner: 'publication', source: id,
			command: 'v1', args: [], env: {}, transports: { mcp_http: true }
		});
		if (url.endsWith('/servers/mine')) return Response.json({
			id, revision: 'v1', version: '1.0.0', input: { title: 'East' }, inputSchema: schema,
			missing_dependencies: ['example/notes'], unavailable_steps: ['org.news/sentence'],
			upgrade: { id, version: '2.0.0', inputSchema: schema }
		});
		if (url.includes('/revisions')) return Response.json([
			{ revision: 'earlier', version: '1.0.0', title: 'Before edit' }
		]);
		const body = JSON.parse(String(init?.body ?? '{}'));
		if (url.endsWith('/preview') && body.edit.server_id === 'mine' && body.edit.revision === 'v1'
			&& body.edit.upgrade && body.input.title === 'East') return Response.json({
			title: 'East', tools: ['search_v2'], resources: [], prompts: [], preview_id: 'candidate'
		});
		if (url.endsWith('/preview') && body.edit.restore === 'earlier' && body.edit.revision === 'v1'
			&& Object.keys(body.input).length === 0) return Response.json({
			input: { title: 'Earlier author input' }, title: 'Before edit', tools: ['original_search'], resources: [], prompts: [], preview_id: 'restored'
		});
		if (url.endsWith('/commit') && body.preview_id === 'restored') return Response.json({ id: 'mine' });
		if (url.endsWith('/commit') && body.preview_id === 'candidate') return Response.json({ id: 'mine' });
		return Response.json({ user: { role: 'member' } });
	});
	view = mount(Edit, { target });
}

afterEach(async () => { await unmount(view); vi.unstubAllGlobals(); vi.clearAllMocks(); });

it('previews the approved upgrade before publishing it', async () => {
	openEditor();
	await vi.waitFor(() => expect(button('Upgrade to 2.0.0')).toBeDefined());
	expect(target.querySelector('[role=status]')?.textContent).toContain('Missing pinned dependencies: example/notes');
	expect(target.querySelector('[role=status]')?.textContent).toContain('Preview the approved upgrade');
	button('Upgrade to 2.0.0')!.click();
	await vi.waitFor(() => expect(button('Preview')).toBeDefined());
	button('Preview')!.click();
	await vi.waitFor(() => expect(target.textContent).toContain('search_v2'));
	button('Publish changes')!.click();
	await vi.waitFor(() => expect(goto).toHaveBeenCalledWith('/server/mine'));
});

it('reviews a historical revision before restoring it', async () => {
	openEditor();
	await vi.waitFor(() => expect(button('Revision history')).toBeDefined());
	button('Revision history')!.click();
	await vi.waitFor(() => expect(button('Preview rollback')).toBeDefined());
	button('Preview rollback')!.click();
	await vi.waitFor(() => expect(target.textContent).toContain('original_search'));
	expect(target.textContent).toContain('Earlier author input');
	button('Restore revision')!.click();
	await vi.waitFor(() => expect(goto).toHaveBeenCalledWith('/server/mine'));
});

it('names the unavailable implementation when reopening a published workflow', async () => {
	openEditor();
	await vi.waitFor(() => expect(target.textContent).toContain('Unavailable workflow steps: org.news/sentence'));
});
