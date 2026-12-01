import { request } from './api';
import { BEARER_TOKEN_PLACEHOLDER, type InstallOption } from './install';

export const pluginPath = '/settings/plugins';
const plugins = pluginPath;

export function pluginPost<T>(path: string, body: unknown) {
	return request<T>(pluginPath + path, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body) });
}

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

export interface Release {
	id: string; version: string; tag?: string; digest: string; repository: string;
	host_api: string; runtime: string; contributions: string[]; grants: string[];
	dependencies: Record<string, string>;
	summary: string; reviewed_by: string; publisher_trusted?: boolean; status: string; reason?: string; advisory?: string;
}

export interface UpdateOption {
	source: string | null; repository: string; version?: string; tag?: string; digest: string; reviewed_by: string | null;
}

export interface UpdateCheck {
	packages: Record<string, { selected: string; options: UpdateOption[] }>;
	errors: Record<string, string>;
}

export interface Managed {
	id: string; mount_conflict: boolean; updates?: UpdateOption[]; selected: string | null; staged: string | null; revision: number; dependents: string[];
	releases: Record<string, Omit<Release, 'summary' | 'reviewed_by' | 'status'> & {
		also_listed?: Record<string, string>; approved_before: boolean; sources: Record<string, { repository: string; reviewed_by: string | null }>;
	}>;
}

export interface RecoveryReport {
	managed?: Managed[];
	withdrawals?: Record<string, {source: string; reason: string; advisory: string}>;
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

export async function recipesFor(target: string, endpoint: string): Promise<ClientRecipe[]> {
	const recipes = await request<ClientRecipe[]>(`${plugins}/recipes?target=${encodeURIComponent(target)}`);
	// client.recipe@1 supplies exactly its authored URL field and an optional bearer placeholder.
	// The recipe list and the displayed endpoint can reflect different Network settings revisions.
	return recipes.filter(recipe => {
		const values = Object.values(recipe.config);
		return values.includes(endpoint) && (values.length === 1 ||
			(values.length === 2 && values.includes(BEARER_TOKEN_PLACEHOLDER)));
	});
}

export function recipeInstallOption(recipe: ClientRecipe, token?: string): InstallOption {
	const config = token ? Object.fromEntries(Object.entries(recipe.config).map(([key, value]) =>
		[key, value === BEARER_TOKEN_PLACEHOLDER ? token : value])) : recipe.config;
	return { kind: 'json', group: 'Generic', label: recipe.id, value: JSON.stringify(config, null, 2) };
}

export async function recipeInstallOptions(target: string, endpoint: string): Promise<InstallOption[]> {
	return (await recipesFor(target, endpoint)).map(recipe => recipeInstallOption(recipe));
}
