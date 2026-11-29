import { request } from '#lib/api.js';

export interface ResourceContent {
	uri: string;
	mime_type: string | null;
	text?: string;
	blob?: string;
}

export interface ResourcePreview {
	uri: string;
	contents: ResourceContent[];
	truncated: boolean;
}

export function readToolArtifact(serverId: string, handle: string): Promise<ResourcePreview> {
	return request<ResourcePreview>(`/servers/${encodeURIComponent(serverId)}/library/read`, {
		method: 'POST',
		headers: { 'content-type': 'application/json' },
		body: JSON.stringify({ handle })
	});
}
