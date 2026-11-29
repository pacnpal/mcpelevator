import { goto } from '$app/navigation';
import { mount, unmount } from 'svelte';
import { expect, it, vi } from 'vitest';
import Page from './+page.svelte';

vi.mock('$app/navigation', () => ({ goto: vi.fn() }));

it('reviews the published page before creating the Server from its receipt', async () => {
	const target = document.body.appendChild(document.createElement('div'));
	const blueprint = 'org.mcpelevator/runbook-studio';
	const fields = { title: { type: 'string' }, pages: { type: 'array', items: {
		properties: { slug: { type: 'string' }, body: { type: 'string' }, published: { type: 'boolean' } },
		required: ['slug', 'body', 'published']
	} } };
	const api = '/api/blueprints/' + blueprint;
	vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
		if (url === '/api/blueprints?publishable=true') return Response.json([
			{ id: blueprint, inputSchema: { properties: fields, required: ['title', 'pages'] } }
		]);
		const body = JSON.parse(String(init?.body ?? '{}'));
		if (url === api + '/preview' && body.input.title === 'Response' &&
			body.input.pages[0].slug === 'on-call' && body.input.pages[0].published)
			return Response.json({ title: 'Response', tools: ['search_runbooks'],
				resources: ['runbook://guides/on-call'], prompts: ['handoff'], preview_id: 'east',
				skills: [{ name: 'handoff', origin: 'org.shift/checklist', grants: ['server.publish'],
					tools: ['find_guides'], change: 'added', files: { 'SKILL.md': 'Confirm the next action.' },
					previous_files: {} }] });
		if (url === api + '/commit' && body.preview_id === 'east') return Response.json({ id: 'owned' });
		if (url === api + '/preview') throw new Error(JSON.stringify(body));
		return Response.json({});
	});
	const page = mount(Page, { target });
	const button = (name: string) => [...target.querySelectorAll('button')].find(b => b.textContent?.trim() === name);
	const field = (label: string) => [...target.querySelectorAll('label')].find(l =>
		l.textContent?.trim() === label)!.querySelector('input,textarea') as HTMLInputElement;
	const fill = (label: string, value: string) => {
		const input = field(label);
		input.value = value;
		input.dispatchEvent(new Event('input', { bubbles: true }));
	};
	try {
		await vi.waitFor(() => expect(button('Runbook Studio')).toBeDefined());
		button('Runbook Studio')!.click();
		await vi.waitFor(() => expect(button('Add item')).toBeDefined());
		fill('Title', 'Response');
		button('Add item')!.click();
		await vi.waitFor(() => expect(field('Slug')).toBeDefined());
		fill('Slug', 'on-call');
		fill('Body', 'Page the engineer');
		field('Published').click();
		button('Preview')!.click();
		await vi.waitFor(() => expect(target.textContent).toContain('runbook://guides/on-call'));
		expect(target.textContent).toContain('org.shift/checklist');
		expect(target.textContent).toContain('server.publish');
		expect(target.textContent).toContain('find_guides');
		expect(target.textContent).toContain('Confirm the next action.');
		button('Create Server')!.click();
		await vi.waitFor(() => expect(goto).toHaveBeenCalledWith('/server/owned'));
	} finally {
		await unmount(page);
		target.remove();
		vi.unstubAllGlobals();
	}
});

it('submits displayed required defaults while leaving optional fields absent', async () => {
	const target = document.body.appendChild(document.createElement('div'));
	let input: unknown;
	vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
		if (url === '/api/blueprints?publishable=true') return Response.json([{
			id: 'test/flags', inputSchema: { properties: {
				enabled: { type: 'boolean' }, count: { type: 'integer' }, note: { type: 'string' }
			}, required: ['enabled', 'count'] }
		}]);
		if (url === '/api/blueprints/test/flags/preview') {
			input = JSON.parse(String(init?.body)).input;
			return Response.json({ title: 'Flags', tools: [], resources: [], prompts: [] });
		}
		return Response.json({});
	});
	const page = mount(Page, { target });
	const button = (name: string) => [...target.querySelectorAll('button')].find(b => b.textContent?.trim() === name);
	try {
		await vi.waitFor(() => expect(button('Flags')).toBeDefined());
		button('Flags')!.click();
		await vi.waitFor(() => expect(button('Preview')).toBeDefined());
		button('Preview')!.click();
		await vi.waitFor(() => expect(input).toEqual({ enabled: false, count: 0 }));
	} finally {
		await unmount(page);
		target.remove();
		vi.unstubAllGlobals();
	}
});
