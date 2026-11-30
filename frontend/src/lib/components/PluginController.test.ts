import { flushSync, mount, unmount } from 'svelte';
import { expect, it, vi } from 'vitest';
import PluginController from './PluginController.svelte';

const api = vi.hoisted(() => ({request: vi.fn(), errorMessage: String}));
vi.mock('#lib/api.js', () => api);

function click(target: HTMLElement, label: string) {
	const button = Array.from(target.querySelectorAll('button')).find(b => b.textContent?.trim() === label);
	expect(button).toBeDefined();
	button!.click();
	flushSync();
}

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
	try {
		click(target, 'Manage integration');
		await vi.waitFor(() => expect(target.textContent).toContain('Adopt record 82'));
		click(target, 'Connection');
		expect(target.querySelector('input[type=password]')).toBeTruthy();
		click(target, 'Endpoints');
		expect(target.textContent).toContain('Scoped token');
		click(target, 'Synchronization');
		click(target, 'Approve reviewed change');
		await vi.waitFor(() => expect(api.request).toHaveBeenCalledWith('/settings/plugins/org.example/inventory/controller/approve',
			expect.objectContaining({method:'POST',body:JSON.stringify({approval:panel.review})})));
	} finally { await unmount(instance); target.remove(); }
});

it('ignores a late poll and reloads a conflicting save using the current form schema', async () => {
	const panel = {
		form: {title:'Sample', fields:[{key:'name', kind:'text', stage:'connection', label:'Name'}], modes:{token:'Scoped token'}},
		hostname:'test.example', registry:{alpha:{name:'Alpha',path:'/s/alpha/mcp'}, beta:{name:'Beta',path:'/s/beta/mcp'}},
		revision:'r1', status:'ready', message:'Original', targets:{alpha:'removed',beta:'token',retired:'token'},
		config:{name:'Alice', obsolete:'retired'}
	};
	const saved = {...panel, revision:'r2', message:'Current', config:{name:'Bob', obsolete:'old'}};
	const late = Promise.withResolvers<typeof panel>();
	api.request.mockReset().mockResolvedValueOnce(panel).mockReturnValueOnce(late.promise)
		.mockResolvedValueOnce({...panel, message:'Synced'}).mockRejectedValueOnce({status:409})
		.mockResolvedValueOnce(saved).mockResolvedValueOnce(saved);
	const target = document.createElement('div');
	vi.useFakeTimers();
	const instance = mount(PluginController, {target, props:{id:'org.example/test'}});
	try {
		click(target, 'Manage integration');
		await vi.advanceTimersByTimeAsync(5000);
		click(target, 'Resynchronize');
		await vi.advanceTimersByTimeAsync(0);
		late.resolve(panel);
		await vi.advanceTimersByTimeAsync(0);
		expect(target.textContent).toContain('Synced');
		click(target, 'Save and reconcile');
		await vi.advanceTimersByTimeAsync(0);
		click(target, 'Discard edits and reload saved configuration');
		await vi.advanceTimersByTimeAsync(0);
		click(target, 'Save and reconcile');
		const options = api.request.mock.lastCall?.[1];
		const submission = JSON.parse(options.body);
		expect(submission.revision).toBe('r2');
		expect(submission.config).toEqual({name:'Bob'});
		expect(submission.targets).toEqual({beta:'token'});
	} finally { await unmount(instance); vi.useRealTimers(); }
});
