import { mount, tick, unmount } from 'svelte';
import { expect, it, vi } from 'vitest';
import Page from './+page.svelte';

vi.mock('$app/navigation', () => ({ goto: vi.fn() }));

it('previews a graph edited with the approved formatter', async () => {
	const target = document.body.appendChild(document.createElement('div'));
	let submitted: unknown;
	const step = 'org.words/format';
	vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
		if (url === '/api/blueprints?publishable=true') return Response.json([{
			id: 'org.flows/workflow-builder', workflowSteps: [{ id: step, input: 'string', output: 'string' }],
			inputSchema: { properties: { nodes: { type: 'array', items: {
				properties: { id: { type: 'string' }, source: { type: 'string' }, step: { type: 'string' }, prefix: { type: 'string' } }
			} } }, required: ['nodes'] }
		}]);
		if (url.endsWith('/preview')) {
            submitted = JSON.parse(String(init?.body)).input;
            return Response.json({title: 'Reviewed workflow', tools: ['run'], prompts: [], resources: [],
                workflow: [{id: 'published', source: '', step, input: 'string', output: 'string', prefix: 'Reviewed '}],
                preview_id: 'receipt'});
        }
		return Response.json({});
	});
	const page = mount(Page, { target });
	const button = (name: string) => [...target.querySelectorAll('button')].find(b => b.textContent?.trim() === name);
	try {
		await vi.waitFor(() => expect(button('Workflow Builder')).toBeDefined());
		button('Workflow Builder')!.click();
		await tick();
		expect(button('Add step')).toBeDefined();
		button('Add step')!.click();
		await tick();
		button('Add step')!.click();
		await tick();
		const graph = target.querySelector('[aria-label="Workflow graph"]');
		expect(graph?.textContent).toContain('step-1 → step-2');
		expect(graph?.textContent).toContain('string → string');
		const prefix = target.querySelector('input[aria-label="Prefix for step-2"]') as HTMLInputElement;
		prefix.value = 'Done ';
		prefix.dispatchEvent(new Event('input', { bubbles: true }));
		button('Preview')!.click();
		await vi.waitFor(() => expect(submitted).toEqual({ nodes: [
			{ id: 'step-1', source: '', step, prefix: '' },
			{ id: 'step-2', source: 'step-1', step, prefix: 'Done ' }
		] }));
		expect(target.querySelector('[aria-label="Reviewed workflow"]')?.textContent).toContain('published');
	} finally {
		await unmount(page);
		target.remove();
		vi.unstubAllGlobals();
	}
});
