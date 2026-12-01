// mcpelevator's own server export format (backend: app/registry/portable.py).
// One document carries every exported server's full config and plain env values;
// secret values are never in it, only their keys (`withheld_env`).

import { request } from './api';

export const EXPORT_FORMAT = 'mcpelevator.servers';

export interface PortableServer {
	name: string;
	runner: string;
	command: string;
	args: string[];
	env: Record<string, string>;
	withheld_env: string[];
	withheld_oauth_client_secret: boolean;
	// …and the rest of the launch/exposure config, carried through untouched.
	[field: string]: unknown;
}

export interface ServerExport {
	format: typeof EXPORT_FORMAT;
	version: number;
	exported_at: string;
	servers: PortableServer[];
	omitted: { name: string; reason: string }[];
}

/** Every server the caller can see, or just `ids`. */
export function exportServers(ids?: string[]): Promise<ServerExport> {
	const q = new URLSearchParams();
	for (const id of ids ?? []) q.append('ids', id);
	const qs = q.toString();
	return request<ServerExport>(`/servers/export${qs ? `?${qs}` : ''}`);
}

export function isServerExport(raw: unknown): raw is { format: string; servers?: unknown } {
	return !!raw && typeof raw === 'object' && (raw as { format?: unknown }).format === EXPORT_FORMAT;
}

export interface ExportPreviewEntry {
	name: string;
	runner: string;
	command: string;
	args: string[];
	withheld: string[];
	skip: boolean;
	reason?: string;
}

/** What importing an export document would create, or why it can't be read. */
export function previewExport(
	raw: { format: string; servers?: unknown; version?: unknown }
): { entries: ExportPreviewEntry[] } | { error: string } {
	if (raw.version !== 1) return { error: `Unsupported export version ${JSON.stringify(raw.version)}.` };
	if (!Array.isArray(raw.servers)) return { error: 'The export has no `servers` list.' };
	if (raw.servers.length === 0) return { error: 'The export contains no servers.' };
	const entries = raw.servers.map((item, i): ExportPreviewEntry => {
		const e = (item && typeof item === 'object' ? item : {}) as Partial<PortableServer>;
		const name = typeof e.name === 'string' && e.name.trim() ? e.name : `servers[${i}]`;
		const runner = typeof e.runner === 'string' ? e.runner : '';
		const withheld = [
			...(Array.isArray(e.withheld_env) ? e.withheld_env.map(String) : []),
			...(e.withheld_oauth_client_secret === true ? ['OAuth client secret'] : [])
		];
		return {
			name,
			runner,
			command: typeof e.command === 'string' ? e.command : '',
			args: Array.isArray(e.args) ? e.args.map(String) : [],
			withheld,
			skip: !runner,
			reason: runner ? undefined : 'No runner specified'
		};
	});
	return { entries };
}

export function exportFilename(now = new Date()): string {
	return `mcpelevator-servers-${now.toISOString().slice(0, 10)}.json`;
}

/** Hand a JSON value to the browser as a file download. */
export function saveJson(filename: string, data: unknown): void {
	const blob = new Blob([JSON.stringify(data, null, 2) + '\n'], { type: 'application/json' });
	const url = URL.createObjectURL(blob);
	const link = document.createElement('a');
	link.href = url;
	link.download = filename;
	link.click();
	URL.revokeObjectURL(url);
}
