import { request } from '#lib/api.js';

export type CaseInput = {
	required_for_publication?: boolean;
	publication_group?: string | null;
	label: string;
	tool_name: string;
	arguments: Record<string, unknown>;
	assertions: { pointer: string; equals: unknown }[];
	timeout_s: number;
};

export type SavedCase = CaseInput & {
	id: string;
	route: string;
	upstream_name: string;
	contract_revision: string;
	pending_run_id: string | null;
	reconcile_after: number | null;
};

export type CaseResult = {
	status: 'passed' | 'failed' | 'unknown';
	failure: 'target' | 'schema' | 'assertion' | 'tool' | 'protocol' | 'transport' | 'deadline' | null;
	detail: string | null;
	pointer: string | null;
	target: {
		route: string;
		server_id: string;
		server_slug: string;
		tool_name: string;
		upstream_name: string;
	} | null;
};

type ContractProvenance = {
	route: string;
	observed_at: number;
	config_revision: string;
	activation_started_at: string | null;
	contract_revision: string;
};

export type CaseContractComparison = {
	status: 'unchanged' | 'rerun' | 'unknown';
	reason: 'no_baseline' | 'expired_baseline' | 'route_changed' | 'caller_changed' |
		'incomplete_discovery' | 'group_exposure_unavailable' | null;
	upstream_name: string;
	saved_name_available: boolean | null;
	baseline: ContractProvenance | null;
	current: ContractProvenance | null;
	changes: { field: string; source: 'tools/list' | 'tool_overrides' | 'group_hub'; before: unknown; after: unknown }[];
};

function casePath(serverId: string, caseId?: string): string {
	const path = `/servers/${encodeURIComponent(serverId)}/playground/cases`;
	return caseId ? `${path}/${encodeURIComponent(caseId)}` : path;
}

function verificationHeader(token: string): Record<string, string> {
	return token ? { 'X-MCPE-Verification-Token': token } : {};
}

export function listCases(serverId: string): Promise<SavedCase[]> {
	return request(casePath(serverId));
}

export function checkCaseContracts(serverId: string, token: string): Promise<{
	cases: Record<string, CaseContractComparison>;
}> {
	return request(`${casePath(serverId)}/contract-check`, {
		method: 'POST',
		headers: verificationHeader(token)
	});
}

export function saveCase(serverId: string, id: string, input: CaseInput, token: string): Promise<SavedCase> {
	return request(casePath(serverId, id), {
		method: 'PUT',
		headers: { 'content-type': 'application/json', ...verificationHeader(token) },
		body: JSON.stringify(input)
	});
}

export function runCase(serverId: string, id: string, token: string, group?: string, previewId?: string): Promise<CaseResult> {
	const params = new URLSearchParams();
	if (group) params.set('group', group);
	if (previewId) params.set('preview_id', previewId);
	const query = params.size ? `?${params}` : '';
	return request(`${casePath(serverId, id)}/run${query}`, {
		method: 'POST',
		headers: verificationHeader(token)
	});
}

export function deleteCase(serverId: string, id: string): Promise<void> {
	return request(casePath(serverId, id), { method: 'DELETE' });
}

export function reconcileCase(serverId: string, id: string, attempt: string): Promise<void> {
	return request(`${casePath(serverId, id)}/reconcile/${encodeURIComponent(attempt)}`, { method: 'POST' });
}
