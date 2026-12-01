import { describe, expect, it } from 'vitest';

import { exportFilename, isServerExport, previewExport } from './serverExport';

describe('server export documents', () => {
	it('recognizes only the mcpelevator format', () => {
		expect(isServerExport({ format: 'mcpelevator.servers', servers: [] })).toBe(true);
		expect(isServerExport({ mcpServers: {} })).toBe(false);
		expect(isServerExport(null)).toBe(false);
	});

	it('previews each server with the secrets it still needs', () => {
		const preview = previewExport({
			format: 'mcpelevator.servers',
			version: 1,
			servers: [
				{
					name: 'Search',
					runner: 'uvx',
					command: 'uvx',
					args: ['mcp-search'],
					withheld_env: ['API_KEY'],
					withheld_oauth_client_secret: false
				},
				{ name: 'Upstream', runner: 'remote', command: 'https://x/mcp', withheld_oauth_client_secret: true },
				{ command: 'x' }
			]
		});
		expect('entries' in preview && preview.entries).toEqual([
			{ name: 'Search', runner: 'uvx', command: 'uvx', args: ['mcp-search'], withheld: ['API_KEY'], skip: false, reason: undefined },
			{ name: 'Upstream', runner: 'remote', command: 'https://x/mcp', args: [], withheld: ['OAuth client secret'], skip: false, reason: undefined },
			{ name: 'servers[2]', runner: '', command: 'x', args: [], withheld: [], skip: true, reason: 'No runner specified' }
		]);
	});

	it('refuses an unknown version or an empty export', () => {
		expect(previewExport({ format: 'mcpelevator.servers', version: 2, servers: [] })).toHaveProperty('error');
		expect(previewExport({ format: 'mcpelevator.servers', version: 1, servers: [] })).toHaveProperty('error');
	});

	it('names the file by date', () => {
		expect(exportFilename(new Date('2026-12-01T10:00:00Z'))).toBe('mcpelevator-servers-2026-12-01.json');
	});
});

it('requires an explicit selection to include at least one server', async () => {
	const { exportServers } = await import('./serverExport');
	await expect(exportServers([])).rejects.toThrow('Select at least one server');
});

it('previews supported entries that the importer can submit', () => {
	const result = previewExport({format:'mcpelevator.servers', version:1, servers:[
		{name:'Local', runner:'npx', command:'npx'}, {name:'API', runner:'remote', command:'https://inventory.example/mcp'},
		{name:'Unknown', runner:'other'}, {runner:'command', command:'echo'},
	]}, false);
	expect('entries' in result && result.entries.map(entry => entry.skip)).toEqual([true, false, true, true]);
});
