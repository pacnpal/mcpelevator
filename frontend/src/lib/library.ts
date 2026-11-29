import { request } from './api';

export type Prompt = {
	name: string;
	title?: string;
	description?: string;
	arguments?: { name: string; description?: string; required?: boolean }[];
};

type Resource = { name: string; title?: string; description?: string; uri: string };
type Template = Omit<Resource, 'uri'> & { uriTemplate: string };

export type Library = {
	resources: Resource[];
	templates: Template[];
	prompts: Prompt[];
	unavailable: string[];
};

export type Preview = {
	contents: { uri?: string; mime_type?: string; role?: string; text?: string }[];
	truncated: boolean;
};

function libraryPath(serverId: string) {
	return `/servers/${encodeURIComponent(serverId)}/library`;
}

export function listLibrary(serverId: string, signal: AbortSignal): Promise<Library> {
	return request(libraryPath(serverId), { signal });
}

function preview(serverId: string, operation: string, body: object, signal: AbortSignal) {
	return request<Preview>(`${libraryPath(serverId)}/${operation}`, {
		method: 'POST',
		headers: { 'content-type': 'application/json' },
		body: JSON.stringify(body),
		signal
	});
}

export function readResource(serverId: string, uri: string, signal: AbortSignal): Promise<Preview> {
	return preview(serverId, 'read', { uri }, signal);
}

export function readPrompt(
	serverId: string, name: string, args: Record<string, string>, signal: AbortSignal
): Promise<Preview> {
	return preview(serverId, 'prompt', { name, arguments: args }, signal);
}
