import { request } from './api';

const plugins = '/settings/plugins';

export interface PluginReview {
	controller?: boolean;
	namespace: string;
	name: string;
	version: string;
	digest: string;
	grants: string[];
	enabled: boolean;
}

export interface ClientRecipe {
	id: string;
	config: Record<string, string>;
}

export const inventory = () => request<PluginReview[]>(plugins);

export interface RecoveryReport {
	recovery_mode: boolean;
	staged_upgrades: { server_id: string; name: string; blueprint: string; version: string; preview_id: string }[];
	packages: {
		id: string;
		approval: { digest: string; grants: string[] } | null;
		mounted: { digest: string; version: string } | null;
		servers: { id: string; name: string; kind: 'policy' | 'publication'; digest: string }[];
	}[];
}

export const recoveryReport = () => request<RecoveryReport>(`${plugins}/recovery`);
export const disablePackage = (id: string) =>
	request<void>(`${plugins}/${id.split('/').map(encodeURIComponent).join('/')}/approval`, { method: 'DELETE' });

export function setApproval(row: PluginReview) {
	const path = `${plugins}/${encodeURIComponent(row.namespace)}/${encodeURIComponent(row.name)}/approval`;
	return request<void>(path, row.enabled ? { method: 'DELETE' } : {
		method: 'PUT',
		headers: { 'content-type': 'application/json' },
		body: JSON.stringify({ digest: row.digest, grants: row.grants })
	});
}

export const recipesFor = (target: string) =>
	request<ClientRecipe[]>(`${plugins}/recipes?target=${encodeURIComponent(target)}`);
