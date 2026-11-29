import { mount, tick, unmount } from 'svelte';
import { expect, it, vi } from 'vitest';
import Page from './+page.svelte';

vi.mock('$app/navigation', () => ({ goto: vi.fn() }));

it('imports a portable procedure into the selected workspace and shows its shareable template', async () => {
	const target = document.body.appendChild(document.createElement('div'));
	const template = {blueprint: 'org.lab/procedure', input: {
		title: 'Lab comparison', input_name: 'sample', steps: [{step:'org.lab/ms'}]
	}};
	let request: unknown;
	vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
		if (url.includes('/blueprints?')) return Response.json([{
			id: template.blueprint, notebookProvider:'org.lab/notebook', workflowSteps: [],
			inputSchema:{properties:{title:{type:'string'}, steps:{type:'array'}}, required:['title','steps']}
		}]);
		if (url === '/api/servers') return Response.json([{id:'second',name:'Lab'}]);
		if (url.endsWith('/preview')) {
			request = JSON.parse(String(init?.body));
			return Response.json({title:'Lab comparison', tools:[], prompts:[], resources:[], template});
		}
		return Response.json({});
	});
	const page = mount(Page, {target});
	const button = (name: string) => [...target.querySelectorAll('button')].find(b => b.textContent?.trim() === name);
	try {
		await vi.waitFor(() => expect(button('Procedure')).toBeDefined());
		button('Procedure')!.click();
		await tick();
		const field = target.querySelector<HTMLTextAreaElement>('[aria-label="Import procedure template"]');
		expect(field).toBeTruthy();
		field!.value = JSON.stringify(template);
		field!.dispatchEvent(new Event('input', {bubbles:true}));
		button('Use template')!.click();
		await tick();
		const select = target.querySelector<HTMLSelectElement>('[aria-label="Notebook workspace"]')!;
		await vi.waitFor(() => expect(select.querySelector('option[value=second]')).toBeTruthy());
		select.value = 'second';
		select.dispatchEvent(new Event('change', {bubbles:true}));
		await tick();
		button('Preview')!.click();
		await vi.waitFor(() => expect(request).toMatchObject({target:'second', input:template.input}));
		const share = target.querySelector<HTMLTextAreaElement>('[aria-label="Shareable procedure template"]');
		expect(JSON.parse(share!.value)).toEqual(template);
	} finally {
		await unmount(page);
		target.remove();
		vi.unstubAllGlobals();
	}
});
