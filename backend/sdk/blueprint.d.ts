export interface PreviewPlan {
  title: string;
  tools: string[];
  resources: string[];
  prompts: string[];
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
