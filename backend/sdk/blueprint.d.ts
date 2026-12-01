export interface DetachedLaunch {
  runner: 'npx' | 'uvx' | 'command' | 'docker' | 'remote' | 'openapi' | 'graphql';
  command: string;
  args?: string[];
  run_args?: string[];
  cwd?: string | null;
  setup_script?: string;
  repo_url?: string;
  repo_ref?: string;
  post_clone_script?: string;
  openapi_document?: string;
  graphql_schema?: string;
  pin_mcp1?: boolean;
  mcp_http?: boolean;
  rest_openapi?: boolean;
  auth_provider?: 'inherit' | 'none' | 'bearer' | 'oauth';
  disabled_tools?: string[];
  tool_overrides?: Record<string, { name?: string; description?: string; aliases?: string[] }>;
  normalize_schema_dialect?: boolean;
  serialize_client_requests?: boolean;
  attach_stderr_on_error?: boolean;
  oauth?: boolean;
  oauth_scopes?: string;
  oauth_client_mode?: 'inherit' | 'auto' | 'cimd' | 'dcr';
  idle_timeout_s?: number | null;
  start_timeout_s?: number | null;
  repo_build_timeout_s?: number | null;
  health_check_tool?: string | null;
  health_check_arguments?: Record<string, unknown> | null;
  health_check_command?: string | null;
  health_check_interval_s?: number | null;
  /** Required environment variables or upstream headers. Declare names here. */
  required_env?: string[];
}

export interface WorkflowNode {
  id: string;
  source: string;
  step: string;
  prefix: string;
  config?: Record<string, string | number | boolean>;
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
  /** Requires the server.plan grant. Commit uses an existing runner. */
  detached?: DetachedLaunch;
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

export interface ReadService {
  (grant: 'server.name'): Promise<string>;
  implementations(contract: string, method: string): string[];
  hasStep(qualifiedStep: string): boolean;
}

/** The host supplies a directory scoped to the blueprint, Server and ownership generation. */
export interface InspectCell {
  workspace: string;
  target: { document: string; execution_target: string; cell: string };
}

export interface NativeTargetStatus {
  application?: 'connected' | 'disconnected' | 'unknown';
  document?: 'open' | 'closed' | 'unknown';
  execution_target?: 'available' | 'unavailable' | 'unknown';
}

export type CellInspection = {
  native_locator?: string | null;
  native_target?: NativeTargetStatus | null;
} & (
  | { status: 'unavailable' }
  | { before: string; precondition: 'atomic' | 'unsupported'; expected_revision?: string | null }
);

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

/** A skill contribution in an operator-mounted manifest. pack-skills supplies instructions. */
export interface SkillPackContribution {
  point: 'skill.pack@1';
  id: string;
  target: string;
  description: string;
  instructions?: string;
  prompt?: string;
  tools?: string[];
  files?: Record<string, string>;
}

/** An inline host-rendered panel on a published Server's detail page. */
export interface DashboardSlotContribution {
  point: 'ui.slot@1';
  id: string;
  target: string;
  slot: 'server.detail';
  order?: number;
  title: string;
  control: { type: 'text'; field: 'query'; label: string };
  /** The local id of a command declared by this package. */
  action: { command: string; label: string };
}

/** Requires approval of the matching operation in the package's requests. */
export interface DashboardCommandContribution {
  point: 'command@1';
  id: string;
  operation: 'publication.resources';
}

/** Optional manifest declaration. Requires credentials.oauth and credentials.bind. */
export interface ControllerOAuthBinding {
  version: 1;
  binding: string;
  label: string;
  issuer: string;
  authorize: string;
  token: string;
  scopes: string[];
  optionalScopes?: string[];
}

export interface ControllerRequest {
  action: 'discover' | 'preview' | 'sync';
  hostname: string;
  config: Record<string, string>;
  registry: Record<string, {name: string; path: string; generation: string; membership?: string}>;
  targets: Record<string, string>;
  state: Record<string, unknown>;
  credentials: Record<string, string>;
  approval: string;
  continuation?: string;
}

export interface AssertionProfile {
  header: string;
  issuer: string;
  jwks: string;
  audience: string;
  identities: Record<string, string[]>;
  requiredClaims?: Record<string, string>;
  userClaim?: string;
}

export type ControllerEndpoint = {target: string; path: string} & (
  {auth: 'bearer'} | {auth: 'assertion'; assertion: AssertionProfile}
);

export interface ControllerOutcome {
  status: 'ready' | 'progress' | 'review' | 'blocked' | 'retry' | 'discovered';
  message: string;
  state: Record<string, unknown>;
  endpoints?: ControllerEndpoint[];
  review?: string;
  continuation?: string;
  preview?: string[];
  choices?: Record<string, Record<string, string>>;
  recipes?: Record<string, Record<string, unknown>>;
  outputs?: Record<string, string>;
}
