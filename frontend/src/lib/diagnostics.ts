import { request } from '#lib/api.js';

interface Stage {
	stage: string;
	status: 'pass' | 'fail' | 'unknown' | 'unsupported' | 'skipped';
	reason: string;
	evidence: string;
	remedy: string | null;
	elapsed_ms: number;
}

export type AccountStatus = 'unchecked' | 'verified' | 'sign-in-required' | 'vault-unavailable' | 'inconclusive';

export interface ConnectionReport {
	readiness?: { build: 'built' | 'build-required'; account: AccountStatus };
	can_verify_account?: boolean;
	can_wake?: boolean;
	route: string;
	probe_location: string;
	checked_at: string;
	caller_role: string;
	route_credential: string;
	configuration_fingerprint: string;
	generation: string | null;
	protocol_revision: string | null;
	stages: Stage[];
}

export function checkConnection(serverId: string, group = '', revision = '2026-07-28') {
	const query = group ? '?' + new URLSearchParams({ group, protocol_revision: revision }) : '';
	return request<ConnectionReport>(`/servers/${encodeURIComponent(serverId)}/diagnostics${query}`, {
		method: 'POST'
	});
}

export async function verifyAccount(serverId: string): Promise<AccountStatus> {
	const { state } = await request<{ state: string }>(
		`/servers/${encodeURIComponent(serverId)}/account-setup/verify`, { method: 'POST' }
	);
	switch (state) {
		case 'verified':
		case 'sign-in-required':
		case 'vault-unavailable':
			return state;
		default:
			return 'inconclusive';
	}
}
