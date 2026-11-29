import { request } from './api';
import type { ServerSummary } from './types';

export function importDefinition(definition: unknown) {
	return request<ServerSummary>('/servers/import-definition', {
		method: 'POST',
		headers: { 'content-type': 'application/json' },
		body: JSON.stringify(definition)
	});
}

export function exportDefinition(id: string) {
	return request<unknown>(`/servers/${encodeURIComponent(id)}/definition`);
}
