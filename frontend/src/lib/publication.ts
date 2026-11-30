import { request } from './api';

export type Scalar = string | number | boolean;
export type Settings = Record<string, Scalar>;
export type Row = Record<string, Scalar | Settings>;
export type Simple = { type: 'string' | 'integer' | 'boolean' };
export type RowProperty = Simple | { type: 'object'; additionalProperties: true };
type Collection = { type: 'array'; items: { properties: Record<string, RowProperty>; required: string[] } };
export type WorkflowStep = {
	id: string; input: string; output: string; contract?: string; method?: string;
	configuration?: { type: 'object'; properties: Record<string, Simple>; required: string[] };
};
export type Blueprint = {
	notebookProvider?: string;
	workflowSteps?: WorkflowStep[];
	id: string;
	inputSchema: { properties: Record<string, Simple | Collection>; required: string[] };
};
export type AuthoringInput = Record<string, Scalar | Row[]>;
export type Edit = { server_id: string; revision: string; upgrade?: boolean; restore?: string };

export type Definition = Blueprint & {
	input: AuthoringInput;
	revision: string;
	binding_revision?: string;
	missing_dependencies?: string[];
	unavailable_steps?: string[];
	version?: string;
	upgrade?: (Blueprint & { version: string }) | null;
};

export function definition(id: string, serverId: string) {
	return request<Definition>(
		`/blueprints/${id.split('/').map(encodeURIComponent).join('/')}/servers/${encodeURIComponent(serverId)}`
	);
}

export type SkillChange = {
	name: string;
	origin: string;
	grants: string[];
	tools: string[];
	change: 'added' | 'modified' | 'removed' | 'unchanged';
	files: Record<string, string>;
	previous_files: Record<string, string>;
};

type ReviewedNode = WorkflowStep & { source: string; step: string; prefix: string; config?: Settings };
export type Plan = {
	procedure?: {
		workspace: {id: string; name: string; provider: string};
		grants: string[]; inputs: Record<string, string>;
		output: {source: string; field: string}; view: string;
	};
	template?: {blueprint: string; input: AuthoringInput};
	skills?: SkillChange[];
	preview_id?: string;
	title: string;
	tools: string[];
	resources: string[];
	prompts: string[];
	input?: AuthoringInput;
	version?: string;
	pins?: Record<string, { digest: string; grants: string[] }>;
	workflow?: ReviewedNode[];
	workspace?: {
		target: { id: string; label: string; revision: string };
		execution: { location: string; native_target: string };
	};
	execution?: 'detached' | 'plugin-backed';
	detached?: { runner: string; command: string; args?: string[]; required_env: string[] };
};

export const blueprints = () => request<Blueprint[]>('/blueprints?publishable=true');
export const label = (name: string) => name.split(/[-_]/).map(w => w.charAt(0).toUpperCase() + w.slice(1)).join(' ');

export function submit<T>(id: string, action: 'preview' | 'commit', body: unknown) {
	return request<T>(`/blueprints/${id.split('/').map(encodeURIComponent).join('/')}/${action}`, {
		method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body)
	});
}

export type Revision = { revision: string; version: string | null; title: string };

export function history(id: string, serverId: string, offset: number) {
	return request<Revision[]>(
		`/blueprints/${id.split('/').map(encodeURIComponent).join('/')}/servers/${encodeURIComponent(serverId)}/revisions?offset=${offset}`
	);
}
