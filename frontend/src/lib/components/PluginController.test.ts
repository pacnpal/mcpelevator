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

it('connects before a hostname and scopes the unsaved choices to the selected parent', async () => {
	const draft = {
		form: {title:'Inventory', modes:{}, hostnameOptionsFrom:'workspace', fields:[
			{key:'token', kind:'secret', label:'API token', stage:'connection'},
			{key:'workspace', kind:'text', label:'Workspace', stage:'connection'},
			{key:'project', kind:'text', label:'Project', stage:'connection', dependsOn:'workspace'}]},
		registry:{}, revision:'', bound:[], config:{}
	};
	const accountOptions = {a:'Alpha', b:'Beta'};
	api.request.mockReset().mockResolvedValueOnce(draft)
		.mockResolvedValueOnce({...draft, revision:'r1', bound:['token']})
		.mockResolvedValueOnce({choices:{workspace:accountOptions}, message:'Choose a workspace'})
		.mockResolvedValueOnce({choices:{workspace:accountOptions,project:{p:'Alpha project'}}, message:'Choose project'})
		.mockResolvedValueOnce({choices:{workspace:accountOptions,project:{q:'Beta project'}}, message:'Choose project'});
	const target = document.createElement('div');
	const instance = mount(PluginController, {target, props:{id:'org.example/inventory'}});
	try {
		click(target, 'Manage integration');
		await vi.waitFor(() => expect(target.querySelector('input[type=password]')).toBeTruthy());
		expect(target.textContent).not.toContain('Public hostname');
		const token = target.querySelector<HTMLInputElement>('input[type=password]')!;
		token.value = 'local-credential';
		token.dispatchEvent(new Event('input', {bubbles:true}));
		flushSync();
		click(target, 'Connect with credential');
		await vi.waitFor(() => expect(target.textContent).toContain('Alpha'));
		const setup = JSON.parse(api.request.mock.calls[1][1].body);
		expect(setup).toMatchObject({hostname:null,credentials:{token:'local-credential'},targets:{}});
		function select(index: number, value: string) {
			const element = target.querySelectorAll('select')[index];
			element.value = value;
			element.dispatchEvent(new Event('change', {bubbles:true}));
			flushSync();
		}
		select(0,'a');
		await vi.waitFor(() => expect(target.textContent).toContain('Alpha project'));
		select(1,'p');
		const host = target.querySelector<HTMLInputElement>('input[placeholder="mcp.example.com"]')!;
		host.value = 'alpha.example.test';
		host.dispatchEvent(new Event('input', {bubbles:true}));
		flushSync();
		select(0,'b');
		await vi.waitFor(() => expect(target.textContent).toContain('Beta project'));
		expect(target.textContent).not.toContain('Alpha project');
		expect(host.value).toBe('');
		expect(JSON.parse(api.request.mock.lastCall?.[1].body)).toEqual({revision:'r1',config:{workspace:'b'}});
	} finally { await unmount(instance); }
});

it('discovers and saves dependent fields on first setup without credentials', async () => {
	const panel = {
		form: {title:'Inventory', modes:{}, fields:[
			{key:'workspace', kind:'text', label:'Workspace', stage:'connection'},
			{key:'project', kind:'text', label:'Project', stage:'connection', dependsOn:'workspace'}]},
		registry:{}
	};
	const base = '/settings/plugins/org.example/inventory/controller';
	const submissions: Record<string,unknown>[] = [];
	api.request.mockReset().mockImplementation(async (url, init) => {
		if (!init) return panel;
		const body = JSON.parse(init.body);
		if (url === base && init.method === 'PUT') {
			submissions.push(body);
			return {...panel, ...body, revision:'r1'};
		}
		if (url === base + '/discovery/options' && body.revision === 'r1') {
			return {choices:{workspace:{w1:'Research'}, project:body.config.workspace === 'w1' ? {p3:'Reports'} : {}},
				message:'Choose a resource'};
		}
		throw new Error('Unexpected administration request');
	});
	const target = document.createElement('div');
	const instance = mount(PluginController, {target, props:{id:'org.example/inventory'}});
	try {
		click(target, 'Manage integration');
		await vi.waitFor(() => expect(target.textContent).toContain('Public hostname'));
		expect(target.textContent).not.toContain('Connect with credential');
		click(target, 'Discover resources');
		await vi.waitFor(() => expect(target.textContent).toContain('Research'));
		expect(submissions).toEqual([{hostname:null, config:{}, targets:{}, credentials:{}, revision:''}]);
		const workspace = target.querySelector('select')!;
		workspace.value = 'w1';
		workspace.dispatchEvent(new Event('change', {bubbles:true}));
		await vi.waitFor(() => expect(target.textContent).toContain('Reports'));
		const project = target.querySelectorAll('select')[1];
		project.value = 'p3';
		project.dispatchEvent(new Event('change', {bubbles:true}));
		const hostname = target.querySelector<HTMLInputElement>('input[placeholder="mcp.example.com"]')!;
		hostname.value = 'inventory.example.test';
		hostname.dispatchEvent(new Event('input', {bubbles:true}));
		flushSync();
		click(target, 'Save and reconcile');
		await vi.waitFor(() => expect(submissions.at(-1)).toEqual({hostname:'inventory.example.test',
			config:{workspace:'w1',project:'p3'}, targets:{}, credentials:{}, revision:'r1'}));
	} finally { await unmount(instance); }
});
