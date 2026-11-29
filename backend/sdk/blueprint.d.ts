export interface WorkflowNode {
  id: string;
  source: string;
  step: string;
  prefix: string;
}

export interface WorkflowStepInput<Value extends string | number | boolean = string> {
  value: Value;
  prefix: string;
}

export interface PreviewPlan {
  title: string;
  tools: string[];
  resources: string[];
  prompts: string[];
  /** Requires the server.publish grant. Page and message keys match the preview lists. */
  publication?: {
    workflow?: WorkflowNode[];
    pages: Record<string, string>;
    messages: Record<string, string>;
  };
}

export type ReadService = (grant: 'server.name') => Promise<string>;

/** The host supplies a directory scoped to the blueprint, Server and ownership generation. */
export interface InspectCell {
  workspace: string;
  target: { document: string; execution_target: string; cell: string };
}

export type CellInspection =
  | { status: 'unavailable' }
  | { before: string; precondition: 'atomic' | 'unsupported'; expected_revision?: string | null };

export interface LookupCellChange {
  workspace: string;
  operation_id: string;
}

export interface ApplyCell extends InspectCell {
  operation_id: string;
  before: string;
  replacement: string;
  precondition: 'atomic';
  expected_revision: string;
}

export type CellEditResult =
  | { status: 'conflict' }
  | { status: 'applied'; revision?: string; undo_receipt?: string };

export interface SetupProvider {
  point: 'server.setup@1';
  namespace: string;
  name: string;
  version: string;
  runner: 'command';
  repo_url: string;
  repo_ref: string;
  build: string;
  runtime: string[];
  login: string[];
  verify: string[];
  logout: string[];
  profile_env: string;
  storage: 'system-vault' | 'memory';
  terminal?: string[];
  vault_env?: string;
  login_method: 'browser' | 'device-code';
}
