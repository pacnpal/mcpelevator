import { flushSync, mount, unmount } from 'svelte';
import { expect, it, vi } from 'vitest';
import PluginController from './PluginController.svelte';

const api = vi.hoisted(() => ({request: vi.fn(), errorMessage: String}));
vi.mock('#lib/api.js', () => api);

it('renders package-defined setup and approves the exact reviewed change', async () => {
	const panel = {
		form: {title: 'Inventory manager', fields: [{key:'credential',kind:'secret',label:'Account key',stage:'connection'}], modes:{token:'Scoped token'}},
		registry: {alpha:{name:'Alpha',path:'/s/alpha/mcp'}}, hostname: 'test.example', revision: 'r1',
		status:'review', message:'Adopt record 82', review:'a'.repeat(64)
	};
	api.request.mockResolvedValue(panel);
	const target = document.createElement('div');
	document.body.append(target);
	const instance = mount(PluginController,{target,props:{id:'org.example/inventory'}});
	const click = (label: string) => {
		const button = Array.from(target.querySelectorAll('button')).find(b => b.textContent?.trim() === label);
		expect(button).toBeDefined();
		button!.click();
		flushSync();
	};
	try {
		click('Manage integration');
		await vi.waitFor(() => expect(target.textContent).toContain('Adopt record 82'));
		click('Connection');
		expect(target.querySelector('input[type=password]')).toBeTruthy();
		click('Endpoints');
		expect(target.textContent).toContain('Scoped token');
		click('Synchronization');
		click('Approve reviewed change');
		await vi.waitFor(() => expect(api.request).toHaveBeenCalledWith('/settings/plugins/org.example/inventory/controller/approve',
			expect.objectContaining({method:'POST',body:JSON.stringify({approval:panel.review})})));
	} finally { await unmount(instance); target.remove(); }
});
