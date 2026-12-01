import { flushSync, mount, unmount } from 'svelte';
import { afterEach, expect, it, vi } from 'vitest';

import type { CatalogServer, CatalogSource } from '#lib/types.js';
import Catalog from './+page.svelte';

const sources: CatalogSource[] = [
	{ id: 'official', label: 'MCP Registry', install_support: 'auto', attribution_url: null },
	{ id: 'glama', label: 'Glama', install_support: 'manual', attribution_url: 'https://glama.ai' }
];

function server(source: string, name: string, title: string, fields: Partial<CatalogServer> = {}): CatalogServer {
	return {
		source, id: name, name, title, description: '', version: null, status: 'active',
		registry_types: [], installable: false, repository_url: null, web_url: null, ...fields
	};
}

const listings = {
	official: [
		server('official', 'io.aaa/archive', 'Echo', { status: 'deprecated', installable: true, registry_types: ['npm'] }),
		server('official', 'io.bbb/demo', 'Alpha', { registry_types: ['mcpb'] }),
		server('official', 'io.zzz/current', 'Zulu', { installable: true, registry_types: ['npm'] })
	],
	glama: [
		server('glama', 'acme/bravo', 'Bravo'),
		server('glama', 'acme/alpha', 'Alpha'),
		{ ...server('glama', 'acme/zero', 'Zero'), quality_score: 0 },
		{ ...server('glama', 'acme/zulu', 'Zulu'), quality_score: 4.25 }
	]
};

let component: ReturnType<typeof mount> | undefined;

afterEach(() => {
	if (component) void unmount(component);
	document.body.replaceChildren();
	vi.unstubAllGlobals();
});

function render() {
	vi.stubGlobal('fetch', async (path: string) => {
		const url = new URL(path, window.location.origin);
		switch (url.pathname) {
			case '/api/auth/status':
				return Response.json({});
			case '/api/catalog/sources':
				return Response.json(sources);
			case '/api/catalog/servers': {
				const source = url.searchParams.get('source') === 'glama' ? 'glama' : 'official';
				if (source === 'glama' && url.searchParams.get('cursor') === 'glama-page-2') {
					return Response.json({
						source,
						servers: [{ ...server('glama', 'acme/later', 'Later'), quality_score: 5 }],
						next_cursor: null
					});
				}
				return Response.json({
					source,
					servers: listings[source],
					next_cursor: source === 'glama' ? 'glama-page-2' : null
				});
			}
		}
		throw new Error(`Unexpected request ${path}`);
	});
	const target = document.createElement('div');
	document.body.append(target);
	component = mount(Catalog, { target });
	return {
		titles: () => Array.from(target.querySelectorAll('h3'), (title) => title.textContent?.trim()),
		button: (selector: string, label: string) =>
			Array.from(target.querySelectorAll<HTMLButtonElement>(selector))
				.find((button) => button.textContent?.trim() === label)
	};
}

it('shows active, installable MCP Registry servers first and keeps type filtering available', async () => {
	const view = render();
	await vi.waitFor(() => expect(view.titles()).toHaveLength(3));
	expect(view.titles()).toEqual(['Zulu', 'Alpha', 'Echo']);

	view.button('[aria-label="Filter by type"] button', 'npm')?.click();
	flushSync();
	expect(view.titles()).toEqual(['Zulu', 'Echo']);
});

it('ranks Glama cards by score with name fallback and keeps load more working', async () => {
	const view = render();
	await vi.waitFor(() => expect(view.titles()).toHaveLength(3));
	view.button('[role=tab]', 'Glama')?.click();
	await vi.waitFor(() => expect(view.titles()).toHaveLength(4));
	expect(view.titles()).toEqual(['Zulu', 'Zero', 'Alpha', 'Bravo']);

	view.button('button', 'Load more')?.click();
	await vi.waitFor(() => expect(view.titles()).toEqual(['Later', 'Zulu', 'Zero', 'Alpha', 'Bravo']));
});
