import { mount, unmount } from 'svelte';
import { expect, it, vi } from 'vitest';
import Plugins from './Plugins.svelte';

it('shows the digest and grants and approves the reviewed bundle', async () => {
	const row = { namespace: 'org.example', name: 'studio', digest: 'abcd', grants: ['endpoint.url'], enabled: false };
	const writes: unknown[] = [];
	vi.stubGlobal('fetch', async (path: string, init: RequestInit) => {
		if (path.endsWith('/recovery')) return Response.json({ recovery_mode: false, packages: [] });
		if (path === '/api/auth/status') return Response.json({ authenticated: true });
		if (path.endsWith('/approval') && init.method === 'PUT') {
			writes.push(JSON.parse(String(init.body)));
			row.enabled = true;
			return new Response(null, { status: 204 });
		}
		return Response.json([row]);
	});
	const root = document.createElement('div');
	const component = mount(Plugins, { target: root });
	try {
		await vi.waitFor(() => expect(root.textContent).toContain('abcd'));
		expect(root.textContent).toContain('endpoint.url');
		root.querySelector('button')!.click();
		await vi.waitFor(() => expect(root.textContent).toContain('Disable'));
		expect(writes).toEqual([{ digest: 'abcd', grants: ['endpoint.url'] }]);
	} finally {
		await unmount(component);
		vi.unstubAllGlobals();
	}
});

it('lets an admin inspect the affected Server and disable a missing package during recovery', async () => {
	const root = document.createElement('div');
	const writes: string[] = [];
	const report = { recovery_mode: true, packages: [{
		id: 'org.example/studio', mounted: null, approval: { digest: 'prior-digest', grants: [] },
		servers: [{ id: 'east', name: 'East lab', kind: 'publication', digest: 'prior-digest' }]
	}] };
	vi.stubGlobal('fetch', async (path: string, init?: RequestInit) => {
		if (path.endsWith('/recovery')) return Response.json(report);
		if (init?.method === 'DELETE') {
			writes.push(path);
			return new Response(null, { status: 204 });
		}
		return Response.json([]);
	});
	const component = mount(Plugins, { target: root });
	try {
		await vi.waitFor(() => expect(root.textContent).toContain('Plugin recovery mode'));
		expect(root.querySelector('a')?.getAttribute('href')).toBe('/server/east');
		expect(root.textContent).toContain('East lab');
		expect(root.textContent).toContain('prior-digest');
		Array.from(root.querySelectorAll('button')).find((button) => button.textContent?.includes('Disable'))!.click();
		await vi.waitFor(() => expect(writes).toEqual(['/api/settings/plugins/org.example/studio/approval']));
	} finally {
		await unmount(component);
		vi.unstubAllGlobals();
	}
});

it('resumes the signed-in admin’s exact staged upgrade after a normal boot', async () => {
	const root = document.createElement('div');
	const writes: unknown[] = [];
	vi.stubGlobal('fetch', async (path: string, init?: RequestInit) => {
		if (path.endsWith('/recovery')) return Response.json({
			recovery_mode: false, packages: [], staged_upgrades: writes.length ? [] : [{
				server_id: 'east', name: 'East lab', version: '2.0.0', blueprint: 'org.example/studio', preview_id: 'saved-review'
			}]
		});
		if (path.endsWith('/commit')) writes.push([path, JSON.parse(String(init?.body))]);
		return Response.json([]);
	});
	const component = mount(Plugins, { target: root });
	try {
		await vi.waitFor(() => expect(root.textContent).toContain('saved-review'));
		expect(root.textContent).toContain('East lab');
		expect(root.textContent).toContain('2.0.0');
		root.querySelector('button')!.click();
		await vi.waitFor(() => expect(writes).toEqual([['/api/blueprints/org.example/studio/commit', { preview_id: 'saved-review' }]]));
	} finally {
		await unmount(component);
		vi.unstubAllGlobals();
	}
});

it('checks the publisher, stages its update and waits for local grant approval', async () => {
	const id = 'io.github.example/worker';
	const origin = { direct: { repository: 'direct', reviewed_by: null } };
	const first = { id, repository: 'example/worker', version: '1.0.0', tag: 'v1.0.0', digest: 'a'.repeat(64),
		grants: ['server.name'], dependencies: {}, contributions: ['server.blueprint@1'], runtime: 'python',
		host_api: '^1.0.0', sources: origin, approved_before: true };
	const second = { ...first, version: '1.1.0', tag: 'v1.1.0', digest: 'b'.repeat(64),
		grants: [...first.grants, 'server.publish'], approved_before: false };
	const releases: Record<string, typeof first> = { [first.digest]: first };
	const item = { id, revision: 1, selected: first.digest, staged: null as string | null,
		dependents: [], mount_conflict: false, releases };
	const requests: string[] = [];
	vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
		if (url === '/api/auth/status') return Response.json({ authenticated: true });
		if (url.endsWith('/recovery')) return Response.json({ recovery_mode: false, withdrawals: {},
			managed: [item], packages: [{ id, servers: [{id:'lab', name:'Lab Server', kind:'publication', digest:first.digest}] }] });
		if (url.endsWith('/updates')) {
			requests.push('check');
			return Response.json({ errors: {}, packages: { [id]: { selected: first.digest, options: [{
				source: null, repository: first.repository, tag: second.tag, digest: second.digest, reviewed_by: null
			}] } } });
		}
		if (url.endsWith('/stage')) {
			expect(JSON.parse(String(init?.body))).toEqual({ registry:null, url:first.repository, id,
				tag:second.tag, digest:second.digest, update_from:first.digest });
			requests.push('stage');
			item.releases[second.digest] = second;
			item.staged = second.digest;
			item.revision++;
			return new Response(null, {status:204});
		}
		if (url.endsWith('/approval')) {
			expect(JSON.parse(String(init?.body))).toEqual({ digest:second.digest, grants:second.grants, revision:2 });
			requests.push('approve');
			item.selected = second.digest;
			item.staged = null;
			second.approved_before = true;
			return new Response(null, {status:204});
		}
		return Response.json([{namespace:'io.github.example', name:'worker', ...item.releases[item.selected], enabled:true}]);
	});
	const root = document.createElement('div');
	const component = mount(Plugins, {target: root});
	const button = (label: string) => Array.from(root.querySelectorAll('button')).find(b => b.textContent?.trim() === label);
	try {
		await vi.waitFor(() => expect(button('Check for updates')).toBeDefined());
		button('Check for updates')!.click();
		await vi.waitFor(() => expect(button('Review update')).toBeDefined());
		expect(root.textContent).toContain('Newer version · v1.1.0');
		expect(Array.from(root.querySelectorAll('h3')).filter(h => h.textContent === id)).toHaveLength(1);
		button('Review update')!.click();
		await vi.waitFor(() => expect(button('Approve update')).toBeDefined());
		expect(requests).toEqual(['check', 'stage']);
		expect(item.selected).toBe(first.digest);
		expect(root.textContent).toContain('Grants added · server.publish');
		expect(root.textContent).toContain('Lab Server (publication)');
		button('Approve update')!.click();
		await vi.waitFor(() => expect(root.textContent).toContain('Selected 1.1.0 · Approved'));
		expect(requests).toEqual(['check', 'stage', 'approve']);
	} finally {
		await unmount(component);
		vi.unstubAllGlobals();
	}
});

it.each([false, true])('stages the chosen listed version and excludes withdrawn releases (already installed: %s)', async (alreadyInstalled) => {
	const id = 'org.example/tool';
	const first = {id, repository:'example/tools', tag:'v1.2.0', version:'1.2.0', digest:'a'.repeat(64),
		contributions:[], runtime:'static', grants:[], host_api:'^1.0.0', dependencies:{},
		reviewed_by:'Reviewer', status:'listed', summary:'First release'};
	const newest = {...first,tag:'v1.10.0',version:'1.10.0',digest:'b'.repeat(64),summary:'New release'};
	const withdrawn = {...first,version:'2.0.0',digest:'c'.repeat(64),status:'withdrawn',reason:'Recalled'};
	const installed = {...first,id:'another.tool/tool',digest:'d'.repeat(64)};
	const snapshot = {synced_at:'2026-10-01',entries:[first,withdrawn,newest,installed]};
	const staged: unknown[] = [];
	vi.stubGlobal('fetch',async (url: string, init?: RequestInit) => {
		if (url === '/api/auth/status') return Response.json({authenticated:true});
		if (url.endsWith('/registries')) return Response.json([{repository:'example/registry'}]);
		if (url.includes('/registry?') || url.endsWith('/registry/refresh')) return Response.json(snapshot);
		if (url.endsWith('/recovery')) return Response.json({packages:[],managed:[],recovery_mode:false});
		if (url.endsWith('/stage')) {
			staged.push(JSON.parse(String(init?.body)));
			return new Response(null,{status:204});
		}
		const inventory = [{...installed,namespace:'another.tool',name:'tool',enabled:true}];
		if (alreadyInstalled) inventory.push({...first,namespace:'org.example',name:'tool',enabled:true});
		return Response.json(inventory);
	});
	const root = document.createElement('div');
	const view = mount(Plugins,{target:root});
	const button = (label:string) => Array.from(root.querySelectorAll('button')).find(b => b.textContent?.trim()===label);
	try {
		await vi.waitFor(() => expect(button('Browse registries')).toBeDefined());
		button('Browse registries')!.click();
		const selector = () => root.querySelector<HTMLSelectElement>('select[aria-label="Version of org.example/tool"]')!;
		await vi.waitFor(() => expect(selector()?.value).toBe(newest.digest));
		const listing = selector().closest('label')!.parentElement!;
		const stage = (version: string) => [...listing.querySelectorAll('button')].find(b => b.textContent?.trim() === 'Stage ' + version);
		if (alreadyInstalled) expect(listing.querySelector('a[href="#plugin-org.example/tool"]')?.textContent).toBe('Manage installation');
		expect([...selector().options].map(o=>o.textContent)).toEqual(['2.0.0 · Withdrawn','1.10.0','1.2.0']);
		expect(Array.from(root.querySelectorAll('strong')).filter(n=>n.textContent===id)).toHaveLength(1);
		expect(root.querySelector('a[href="#plugin-another.tool/tool"]')?.textContent).toBe('Manage installation');
		selector().value=withdrawn.digest;
		selector().dispatchEvent(new Event('change',{bubbles:true}));
		await vi.waitFor(() => expect(root.textContent).toContain('Recalled'));
		expect(stage('2.0.0')).toBeUndefined();
		const search=root.querySelector<HTMLInputElement>('input[type=search]')!;
		search.value='1.2.0';
		search.dispatchEvent(new Event('input',{bubbles:true}));
		await vi.waitFor(() => expect(stage('1.2.0')).toBeDefined());
		stage('1.2.0')!.click();
		await vi.waitFor(() => expect(staged).toEqual([{registry:'example/registry',id,
			url:first.repository,tag:'v1.2.0',version:'1.2.0',digest:first.digest}]));
	} finally { await unmount(view); vi.unstubAllGlobals(); }
});

it('reveals a bookmarked managed package when the inventory loads', async () => {
	const previousHash = window.location.hash;
	window.location.hash = '#plugin-org.example%2Fstudio';
	const previousScroll = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'scrollIntoView');
	const scroll = vi.fn();
	Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', { configurable: true, value: scroll });
	vi.stubGlobal('fetch', async (url: string) => {
		if (url === '/api/auth/status') return Response.json({ authenticated: true });
		if (url.endsWith('/recovery')) return Response.json({
			recovery_mode: false,
			packages: [],
			managed: ['org.example/other', 'org.example/studio'].map(id => ({ id, releases: {}, dependents: [] }))
		});
		return Response.json([]);
	});
	const root = document.createElement('div');
	const component = mount(Plugins, { target: root });
	try {
		const heading = await vi.waitFor(() => {
			const target = Array.from(root.querySelectorAll('h3')).find(h => h.textContent === 'org.example/studio');
			expect(target).toBeDefined();
			return target;
		});
		expect(scroll.mock.contexts).toEqual([heading]);
		expect(scroll).toHaveBeenCalledExactlyOnceWith({ block: 'center' });
	} finally {
		await unmount(component);
		vi.unstubAllGlobals();
		window.location.hash = previousHash;
		if (previousScroll) Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', previousScroll);
		else Reflect.deleteProperty(HTMLElement.prototype, 'scrollIntoView');
	}
});
