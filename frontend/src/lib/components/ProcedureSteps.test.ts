import { mount, tick, unmount } from 'svelte';
import { expect, it, vi } from 'vitest';
import ProcedureSteps from './ProcedureSteps.svelte';

it('rehearses the protected review on the selected notebook before publication', async () => {
	const target = document.body.appendChild(document.createElement('div'));
	let edit: unknown;
	let inspection: unknown;
	vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
		if (url.endsWith('/try-step')) return Response.json({value:'12 ms', selection:{step:'lab/ms'}});
		if (url === '/api/blueprints/lab/notebook/servers/project/changes/inspect') {
			inspection = JSON.parse(String(init?.body));
			return Response.json({stages: [{stage: 'bridge', status: 'pass'}],
				native_target: {application: 'disconnected', document: 'open', execution_target: 'available'}});
		}
		if (url === '/api/blueprints/lab/notebook/servers/project/changes/preview') {
			edit = JSON.parse(String(init?.body));
			return Response.json({status:'preview', operation_id:'review-7'});
		}
		return Response.json({});
	});
	const page = mount(ProcedureSteps, {target, props:{workspace:'project', steps:[], change:() => {},
		blueprint:{id:'lab/procedure', notebookProvider:'lab/notebook', inputSchema:{properties:{}, required:[]},
			workflowSteps:[{id:'lab/ms',input:'string',output:'string'}]}}});
	const button = (name: string) => [...target.querySelectorAll('button')].find(b => b.textContent?.trim() === name);
	try {
		expect(button('Preview trial edit')).toBeUndefined();
		for (const [key,value] of Object.entries({document:'north', execution_target:'kernel-1', cell:'summary'})) {
			const input = target.querySelector<HTMLInputElement>(`[name="${key}"]`)!;
			input.value = value;
			input.dispatchEvent(new Event('input', {bubbles:true}));
		}
		await tick();
		button('Check native handoff')!.click();
		await vi.waitFor(() => expect(target.textContent).toContain('Application disconnected'));
		expect(inspection).toEqual({document:'north', execution_target:'kernel-1', cell:'summary'});
		expect(edit).toBeUndefined();

		button('Try step')!.click();
		await vi.waitFor(() => expect(button('Preview trial edit')).toBeDefined());
		button('Preview trial edit')!.click();
		await vi.waitFor(() => expect(target.querySelector('a[href="/?review=review-7"]')).toBeTruthy());
		expect(edit).toEqual({document:'north', execution_target:'kernel-1', cell:'summary', replacement:'12 ms'});
	} finally {
		await unmount(page);
		target.remove();
		vi.unstubAllGlobals();
	}
});
