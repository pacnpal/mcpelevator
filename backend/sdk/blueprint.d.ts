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
    /** Optional titles and citations for published page URIs. */
    artifacts?: Record<string, {
      title: string;
      citation: string;
      kind: 'source' | 'preview' | 'export';
    }>;
    /** The provider's selected object. Omit the revision when it cannot be observed. */
    workspace?: { id: string; label: string; revision?: string };
  };
}

export type ReadService = (grant: 'server.name') => Promise<string>;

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
