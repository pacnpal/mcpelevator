import { request } from '#lib/api.js';

interface Stage {
	stage: string;
	status: 'pass' | 'fail' | 'unknown' | 'unsupported' | 'skipped';
	reason: string;
	evidence: string;
	remedy: string | null;
	elapsed_ms: number;
}

export interface ConnectionReport {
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

export function checkConnection(serverId: string) {
	return request<ConnectionReport>(`/servers/${encodeURIComponent(serverId)}/diagnostics`, {
		method: 'POST'
	});
}
