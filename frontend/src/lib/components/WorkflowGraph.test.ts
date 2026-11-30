import { mount, tick, unmount } from 'svelte';
import { expect, it, vi } from 'vitest';
import BlueprintWizard from './BlueprintWizard.svelte';

vi.mock('$app/navigation', () => ({ goto: vi.fn() }));

it('reviews the selected provider with its declared configuration', async () => {
	const target = document.body.appendChild(document.createElement('div'));
	const submit = vi.fn().mockResolvedValue(Response.json({tools: [], resources: [], prompts: []}));
	vi.stubGlobal('fetch', submit);
	const page = mount(BlueprintWizard, {target, props: {blueprint: {
		id: 'org.press/headline-desk',
		workflowSteps: [
			{id: 'org.words/format', input: 'string', output: 'string'},
			{id: 'org.news/sentence', input: 'string', output: 'string', contract: 'org.editors/headline@1',
				configuration: {type: 'object', properties: {edition: {type: 'string'}}, required: []}}
		],
		inputSchema: {properties: {nodes: {type: 'array', items: {properties: {config: {type: 'object', additionalProperties: true}}, required: []}}}, required: ['nodes']}
	}}});
	const button = (name: string) => [...target.querySelectorAll('button')].find(b => b.textContent?.trim() === name)!;
	try {
		button('Add step').click();
		await tick();
		const select = target.querySelector('select option[value="org.news/sentence"]')!.parentElement as HTMLSelectElement;
		select.value = 'org.news/sentence';
		select.dispatchEvent(new Event('change', {bubbles: true}));
		await tick();
		const control = [...target.querySelectorAll('label')].find(l => l.textContent?.trim() === 'Edition')?.control as HTMLTextAreaElement;
		expect(control).toBeTruthy();
		control.value = 'Late';
		control.dispatchEvent(new Event('input', {bubbles: true}));
		await tick();
		button('Preview').click();
		await vi.waitFor(() => expect(submit).toHaveBeenCalled());
		expect(JSON.parse(submit.mock.calls.at(-1)![1].body).input.nodes).toEqual([
			{id: 'step-1', source: '', step: 'org.news/sentence', prefix: '', config: {edition: 'Late'}}
		]);
	} finally {
		await unmount(page);
		target.remove();
		vi.unstubAllGlobals();
	}
});

it('submits an unconfigured step when the blueprint node has no configuration field', async () => {
	const target = document.body.appendChild(document.createElement('div'));
	const submit = vi.fn().mockResolvedValue(Response.json({tools: [], resources: [], prompts: []}));
	vi.stubGlobal('fetch', submit);
	const page = mount(BlueprintWizard, {target, props: {blueprint: {
		id: 'org.press/headline-desk',
		workflowSteps: [{id: 'org.news/sentence', input: 'string', output: 'string', contract: 'org.editors/headline@1',
			configuration: {type: 'object', properties: {edition: {type: 'string'}}, required: []}}],
		inputSchema: {properties: {nodes: {type: 'array', items: {
			properties: {id: {type: 'string'}, source: {type: 'string'}, step: {type: 'string'}, prefix: {type: 'string'}},
			required: ['id', 'source', 'step', 'prefix']
		}}}, required: ['nodes']}
	}}});
	const button = (name: string) => [...target.querySelectorAll('button')].find(b => b.textContent?.trim() === name)!;
	try {
		button('Add step').click();
		await tick();
		button('Preview').click();
		await vi.waitFor(() => expect(submit).toHaveBeenCalled());
		expect(JSON.parse(submit.mock.calls.at(-1)![1].body).input.nodes).toEqual([
			{id: 'step-1', source: '', step: 'org.news/sentence', prefix: ''}
		]);
		expect(target.textContent).not.toContain('Edition');
	} finally {
		await unmount(page);
		target.remove();
		vi.unstubAllGlobals();
	}
});
