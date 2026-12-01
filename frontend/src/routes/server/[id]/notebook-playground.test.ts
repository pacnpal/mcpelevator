import { mount, tick, unmount } from 'svelte';
import { expect, it, vi } from 'vitest';
import Detail from './+page.svelte';

vi.mock('$app/state', () => ({
	page: { url: new URL('http://localhost/server/lab?tab=tools'), params: { id: 'lab' } }
}));
vi.mock('$app/navigation', () => ({ goto: vi.fn() }));

it('publishes selected successful Playground steps without sending the trial text', async () => {
	const target = document.body.appendChild(document.createElement('div'));
	const id = 'org.mcpelevator/notebook-procedure';
	const step = 'org.words/format';
	let submitted: unknown, committed: unknown;
	vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
		if (url === '/api/servers/lab') return Response.json({
			id: 'lab', slug: 'lab', name: 'Lab', state: 'stopped', enabled: false,
			runner: 'remote', command: 'https://example.invalid', args: [], env: {},
			auth: 'bearer', tools: [], tools_count: 0, urls: {}, transports: {}
		});
		if (url === '/api/blueprints?publishable=true') return Response.json([{
			id, notebookProvider: 'org.mcpelevator/notebook-studio',
			workflowSteps: [{ id: step, input: 'string', output: 'string' }],
			inputSchema: { properties: {title: {type: 'string'}, steps: {type: 'array'}}, required: ['title', 'steps'] }
		}]);
		if (url.endsWith('/try-step')) return Response.json({ value: 'private', selection: { step } });
		if (url.endsWith('/preview')) {
			submitted = JSON.parse(String(init?.body));
			return Response.json({ title: 'Summary', tools: ['prepare_replacement'], resources: [], prompts: [],
				preview_id: 'candidate', procedure: {workspace: {name: 'Lab', id: 'lab'}, view: 'notebook-edit-review',
					grants: ['workspace.change'], inputs: {text: 'string'}, output: {source:'step-1', field:'replacement'}} });
		}
		if (url.endsWith('/commit')) {
			committed = JSON.parse(String(init?.body));
			return Response.json({id:'published'});
		}
		return new Response(null, { status: 404 });
	});
	const page = mount(Detail, { target });
	const btn = (name: string) => [...target.querySelectorAll('button')].find(b => b.textContent?.trim() === name);
	function fill(label: string, value: string) {
		const field = target.querySelector<HTMLInputElement>(`[aria-label="${label}"]`)!;
		field.value = value;
		field.dispatchEvent(new Event('input', {bubbles: true}));
	}
	try {
		await vi.waitFor(() => expect(btn('Notebook Playground')).toBeDefined());
		btn('Notebook Playground')!.click();
		await tick();
		fill('Procedure title', 'Summary');
		fill('Trial text', '  private  ');
		btn('Try step')!.click();
		await vi.waitFor(() => expect(target.textContent).toContain('private'));
		const select = target.querySelector<HTMLInputElement>('input[type=checkbox][aria-label="Select trial 1"]')!;
		select.click();
		await tick();
		btn('Preview')!.click();
		await vi.waitFor(() => expect(submitted).toMatchObject({
			target:'lab', input:{title:'Summary', steps:[{step}]}
		}));
		expect(JSON.stringify(submitted)).not.toContain('private');
		expect(target.textContent).toContain('workspace.change');
		expect(target.textContent).toContain('notebook-edit-review');
		btn('Create Server')!.click();
		await vi.waitFor(() => expect(committed).toEqual({preview_id:'candidate'}));
	} finally {
		await unmount(page);
		target.remove();
		vi.unstubAllGlobals();
	}
});
