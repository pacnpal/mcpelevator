import { mount, unmount } from 'svelte';
import { expect, it, vi } from 'vitest';
import BlueprintWizard from './BlueprintWizard.svelte';

vi.mock('$app/navigation', () => ({ goto: vi.fn() }));

it('rehearses the reviewed candidate on the required group and identifies its fixture', async () => {
	const path = '/api/blueprints/org.lab/units';
	const cases = '/api/servers/active/playground/cases';
	const target = document.body.appendChild(document.createElement('div'));
	const button = (name: string) => [...target.querySelectorAll('button')].find(b => b.textContent?.trim() === name);
	vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
		if (url === path + '/preview') return Response.json({ title: 'Units', preview_id: 'v2', tools: [], resources: [], prompts: [] });
		if (url === cases) return Response.json([{ id: 'case', label: 'Output units', required_for_publication: true, publication_group: 'science' }]);
		if (url === path + '/previews/v2/fixture') return Response.json({ id: 'fixture', slug: 'units-fixture' });
		if (url === '/api/servers/fixture/enable') return Response.json({ enabled: true });
		if (url.startsWith(cases + '/case/run?')) {
			const params = new URLSearchParams(url.split('?')[1]);
			expect([params.get('preview_id'), params.get('group'), init?.method]).toEqual(['v2', 'science', 'POST']);
			return Response.json({status: 'failed', failure: 'assertion', pointer: '/content/0/text',
				target: {route: '/g/science/mcp', server_slug: 'units-fixture', tool_name: 'units-fixture_measure'}});
		}
		return Response.json({ required: false });
	});
	const component = mount(BlueprintWizard, {target, props: {
		blueprint: {id: 'org.lab/units', inputSchema: { properties: {}, required: [] }},
		edit: {server_id: 'active', revision: 'v1'}
	}});
	try {
		button('Preview')!.click();
		await vi.waitFor(() => expect(button('Rehearse candidate')).toBeDefined());
		button('Rehearse candidate')!.click();
		await vi.waitFor(() => expect(button('Start disposable fixture')).toBeDefined());
		button('Start disposable fixture')!.click();
		await vi.waitFor(() => expect(button('Run candidate case')?.disabled).toBe(false));
		button('Run candidate case')!.click();
		await vi.waitFor(() => expect(target.textContent).toContain('/content/0/text'));
		expect(target.textContent).toContain('/g/science/mcp');
		expect(target.textContent).toContain('units-fixture_measure');
	} finally {
		await unmount(component);
		target.remove();
		vi.unstubAllGlobals();
	}
});
