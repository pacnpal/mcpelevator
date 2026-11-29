import { mount, unmount } from 'svelte';
import { expect, it, vi } from 'vitest';
import Page from './+page.svelte';

it('shows the collection and execution evidence before publication', async () => {
	const target = document.body.appendChild(document.createElement('div'));
	vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
		if (url === '/api/blueprints?publishable=true') return Response.json([{
			id: 'org.mcpelevator/research-shelf',
			inputSchema: { properties: { collection: { type: 'string' } }, required: ['collection'] }
		}]);
		const payload = JSON.parse(String(init?.body));
		if (payload.input.collection !== 'coast') return new Response(null, { status: 422 });
		return Response.json({
			title: 'Research Shelf', tools: [], resources: [], prompts: [], preview_id: 'approved',
			workspace: {
				target: { id: 'coast', label: 'Coast collection', revision: 'unknown' },
				execution: { location: 'gateway', native_target: 'unknown' }
			}
		});
	});
	const page = mount(Page, { target });
	const button = (name: string) =>
		[...target.querySelectorAll('button')].find(b => b.textContent?.trim() === name);
	try {
		await vi.waitFor(() => expect(button('Research Shelf')).toBeDefined());
		button('Research Shelf')!.click();
		await vi.waitFor(() => expect(button('Preview')).toBeDefined());
		const collection = target.querySelector('textarea')!;
		collection.value = 'coast';
		collection.dispatchEvent(new Event('input', { bubbles: true }));
		button('Preview')!.click();
		await vi.waitFor(() => expect(button('Create Server')).toBeDefined());
		const facts = [...target.querySelectorAll('dl > div')].map(row =>
			[row.querySelector('dt')?.textContent, row.querySelector('dd')?.textContent]
		);
		expect(facts).toEqual([
			['Target', 'Coast collection (coast)'],
			['Revision', 'unknown'],
			['Execution location', 'gateway'],
			['Native execution target', 'unknown']
		]);
	} finally {
		await unmount(page);
		target.remove();
		vi.unstubAllGlobals();
	}
});
