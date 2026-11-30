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

export interface VerifyObservation {
	observed_at: string;
	machine_ref: string;
	profile_ref: string;
}

export interface AccountCheck {
	account: AccountStatus;
	observation?: VerifyObservation;
}

export interface ConnectionReport {
	readiness?: AccountCheck & { build: 'built' | 'build-required' };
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

export interface NativeCellTarget {
	document: string;
	execution_target: string;
	cell: string;
}

export interface NativeTargetStatus {
	application: 'connected' | 'disconnected' | 'unknown';
	document: 'open' | 'closed' | 'unknown';
	execution_target: 'available' | 'unavailable' | 'unknown';
}

export interface NativeObservation {
	native_locator?: string | null;
	native_target?: NativeTargetStatus;
}

export function checkConnection(serverId: string, group = '', revision = '2026-07-28') {
	const query = group ? '?' + new URLSearchParams({ group, protocol_revision: revision }) : '';
	return request<ConnectionReport>(`/servers/${encodeURIComponent(serverId)}/diagnostics${query}`, {
		method: 'POST'
	});
}

export async function verifyAccount(serverId: string): Promise<AccountCheck> {
	const { state, observation } = await request<{ state: string; observation?: VerifyObservation }>(
		`/servers/${encodeURIComponent(serverId)}/account-setup/verify`, { method: 'POST' }
	);
	switch (state) {
		case 'verified':
		case 'sign-in-required':
		case 'vault-unavailable':
			return { account: state, observation };
		default:
			return { account: 'inconclusive', observation };
	}
}
