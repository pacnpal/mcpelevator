// Shared API contract types for the mcpelevator control panel.
// These mirror the FastAPI backend's response shapes exactly (verified against
// the live backend's OpenAPI schema at /openapi.json).

/** `mcpelevator` is the built-in control-plane server: provisioned, never created. */
export type Runner =
	| 'npx'
	| 'uvx'
	| 'command'
	| 'docker'
	| 'remote'
	| 'openapi'
	| 'graphql'
	| 'publication'
	| 'mcpelevator';

export type ServerState =
	| 'stopped'
	| 'starting'
	| 'running'
	| 'unhealthy'
	| 'failed'
	| 'stopping'
	/** Enabled but quiesced for inactivity; the proxy wakes it on the next request. */
	| 'idle';

export type StartupPhase =
	| 'queued'
	| 'checkout'
	| 'setup'
	| 'bridge'
	| 'readiness'
	| 'health'
	| 'retry_wait';

export type StartupFloor = Exclude<StartupPhase, 'queued' | 'retry_wait'> | 'ready';

export interface StartupStatus {
	/** Absent from older supervisors. */
	floors?: StartupFloor[];
	phase: StartupPhase;
	attempt: number;
	max_attempts: number;
	activation_started_at: string;
	deadline_at: string | null;
	next_retry_at: string | null;
	message: string | null;
}

export interface ServerTransports {
	mcp_http: boolean;
	rest_openapi: boolean;
}

export interface ServerUrls {
	mcp: string | null;
	rest: string | null;
}

export interface ServerSummary {
	id: string;
	slug: string;
	name: string;
	runner: Runner;
	enabled: boolean;
	state: ServerState;
	startup_status: StartupStatus | null;
	transports: ServerTransports;
	urls: ServerUrls;
	/** Effective auth (per-server `inherit` resolved to the global default). */
	auth: AuthProvider;
	/** Whether this enabled server accepts unauthenticated requests in Expose mode. */
	no_auth_when_exposed?: boolean;
	/** Direct access to a managed personal account requires its named owner’s scoped token. */
	requires_owner_token?: boolean;
	/** Current direct request policy, including the built-in control-plane gate. */
	accepts_unauthenticated_requests?: boolean;
	last_error: string | null;
	pid: number | null;
	port: number | null;
	tools_count: number;
	/** The discovered tools' exposed names (after hiding and renames), for search.
	 * Optional so synthetic summaries (the group copy-menu shim) need not carry it. */
	tool_names?: string[];
	/** Owning user (null = admin-owned). `owner_name` is denormalized for the
	 * admin dashboard; members only ever see their own servers. Optional so
	 * synthetic summaries (e.g. the group copy-menu shim) need not carry it. */
	owner_id?: string | null;
	owner_name?: string | null;
}

export interface ListedServer extends ServerSummary {
	/** The current viewer and configuration permit starting this stopped server. */
	can_start: boolean;
}

/** A tool discovered on a running server. */
export interface ServerTool {
	/** Opaque dashboard context for a published comparison. */
	comparison_scope?: string;
	name: string;
	description: string;
	/** The tool's JSON input schema (from the readiness probe). The playground
	 * builds its argument form from this. Absent on tool lists cached before the
	 * field existed. */
	input_schema?: Record<string, unknown>;
	/** Whether the tool declares an MCP `outputSchema`. Schemas are authored by
	 * the upstream server and proxied through unchanged; MCP clients recommend
	 * tools declare one so models can better understand results.
	 * Absent on tool lists cached before this field existed. */
	has_output_schema?: boolean;
	/** The tool's identity BEFORE any operator rename (`tool_overrides`), stamped by the
	 * bridge and read back by the discovery probe. Present only on a renamed tool, where
	 * `name` is the EXPOSED (renamed) value; absent otherwise, where `name` is already the
	 * upstream one. Always key per-tool UI state off `upstream_name ?? name` — an exposed
	 * name is not a stable identity. */
	upstream_name?: string;
}

/** Result of POST /api/servers/{id}/tools/{name}/call (the tool playground).
 * MCP semantics: `is_error` carries the tool's own failure — the call itself
 * transported fine (HTTP 200). */
export interface ToolCallResult {
	is_error: boolean;
	/** Raw MCP content blocks (TextContent, ImageContent, …). */
	content: Record<string, unknown>[];
	structured_content: Record<string, unknown> | null;
	duration_ms: number;
}

/** One tool's calls inside a usage window (GET /api/servers/{id}/usage). */
export interface ToolUsage {
	tool: string;
	calls: number;
	/** When the last of those calls was flushed. Counts are batched, so this can
	 * differ from the exact call time by up to one flush interval. */
	last_call_at: string;
}

/** One bucket of the usage series. Present even when quiet, so a chart renders the
 * whole window without filling gaps itself. */
export interface UsagePoint {
	bucket: string;
	/** Tool invocations in this bucket. */
	calls: number;
	/** Data-plane traffic that wasn't a tool call (initialize, tools/list, SSE). */
	other: number;
}

/** Usage for one server over a trailing window (GET /api/servers/{id}/usage).
 * Counts and last-call timestamps only — arguments and results are never
 * recorded. */
export interface ServerUsage {
	server_id: string;
	since: string;
	/** Width of each series bucket: 3600 (hourly) or 86400 (daily). */
	bucket_seconds: number;
	tool_calls: number;
	other_requests: number;
	last_call_at: string | null;
	/** Busiest first; tools nothing has called are absent (not zero rows). */
	tools: ToolUsage[];
	series: UsagePoint[];
}

/** One server's totals in the instance-wide view (GET /api/usage). Present even
 * at zero — "which of my servers is nothing using?" is half of what it answers. */
export interface UsageServerRow {
	server_id: string;
	slug: string;
	name: string;
	tool_calls: number;
	other_requests: number;
	last_call_at: string | null;
	/** Distinct tools called in the window, against how many the server currently
	 * exposes (0 while it isn't running — nothing has been discovered). */
	tools_called: number;
	tools_known: number;
}

/** One tool's calls in the instance-wide view, carrying the server it belongs to.
 * A discovered tool nothing called appears at `calls: 0`; a tool called under a
 * name its server no longer exposes appears with `known: false`. */
export interface UsageToolRow {
	server_id: string;
	slug: string;
	tool: string;
	calls: number;
	last_call_at: string | null;
	known: boolean;
}

/** One server's call series inside the stacked view. `points` is aligned
 * index-for-index with `InstanceUsage.series` — the timestamps live there and
 * aren't repeated. `server_id` is null on the single "Other" band the servers
 * past the top few fold into. */
export interface UsageBand {
	server_id: string | null;
	slug: string;
	name: string;
	points: number[];
}

/** Tool calls in one UTC hour. Always hourly whatever width the main series was
 * rolled up to, and sparse — quiet hours are absent, not zero rows. */
export interface UsageHour {
	bucket: string;
	calls: number;
}

/** Usage across every server the caller can see (GET /api/usage). Listings come
 * back whole — bounded by servers x tools — so the dashboard filters and sorts in
 * the browser instead of round-tripping per keystroke. */
export interface InstanceUsage {
	since: string;
	bucket_seconds: number;
	tool_calls: number;
	other_requests: number;
	last_call_at: string | null;
	/** Servers with any traffic in the window, out of `servers.length`. */
	active_servers: number;
	servers: UsageServerRow[];
	tools: UsageToolRow[];
	series: UsagePoint[];
	/** First recorded unhealthy transition and count in each affected hour of the one-day series. */
	unhealthy_onsets?: { first_at: string; count: number }[] | null;
	/** The same window split by server, for the stacked view. */
	series_by_server: UsageBand[];
	/** Hourly call counts (UTC) for an activity-by-hour view the client buckets
	 * into the reader's own timezone. */
	hourly: UsageHour[];
}

/** Upstream-OAuth state for a remote server (GET /api/servers/{id}). */
export interface OAuthStatus {
	/** Is this server configured to authenticate upstream via OAuth? */
	enabled: boolean;
	/** Are tokens currently stored (the operator has signed in)? */
	authenticated: boolean;
	/** OAuth is on but no tokens yet — the operator must connect the provider. */
	needs_auth: boolean;
	/** Access-token expiry (unix seconds), if known. */
	expires_at: number | null;
	/** A refresh token exists — renewal is silent until it lapses. */
	has_refresh_token: boolean;
}

// Superset of ServerSummary returned by GET /api/servers/{id}.
export interface ServerDetail extends ServerSummary {
	public_url_check?: PublicUrlCheck | null;
	execution?: 'detached' | 'plugin-backed' | null;
	missing_bindings?: string[];
	command: string;
	args: string[];
	/** Docker runner only: extra `docker run` options placed before the image
	 * (e.g. --name, --shm-size=1g). Always [] for other runners. */
	run_args: string[];
	setup_script: string;
	/** Local runners: a git checkout to launch from ('' = none), its branch/tag/commit
	 * ('' = default branch), and the install/build steps run in it after a clone or update. */
	repo_url: string;
	repo_ref: string;
	post_clone_script: string;
	/** openapi runner only: the pasted/uploaded document. Only present with
	 * `getServer(id, true)`; a blank `command` means one is stored. */
	openapi_document: string;
	/** graphql runner only: the pasted/uploaded schema, likewise only with
	 * `?include_document=true`. */
	graphql_schema?: string;
	/** Whether an openapi document / graphql schema is stored (even when it's left out). */
	document_stored?: boolean;
	/** A secret value reads `HIDDEN_ENV`; send that back to keep it. */
	env: Record<string, string>;
	/** The env keys (headers, for remote/openapi/graphql) whose values are secret. */
	secret_env: string[];
	cwd: string | null;
	/** uvx runner only: the mcp<2 SDK compatibility pin. Always false elsewhere. */
	pin_mcp1: boolean;
	auth_provider: ServerAuthProvider;
	/** Remote runner: authenticate to the upstream via OAuth instead of static headers. */
	oauth: boolean;
	oauth_scopes: string;
	oauth_client_id: string | null;
	/** Whether a static client secret is stored. The secret itself is write-only —
	 * accepted on create/patch but never returned. */
	oauth_has_client_secret: boolean;
	/** Client identity for sign-ins: 'inherit' follows the instance-wide setting;
	 * auto/cimd/dcr pin it for this server. Moot when a static client id is set. */
	oauth_client_mode: ServerOauthClientMode;
	oauth_status: OAuthStatus;
	/** Idle quiescence override in seconds: null = inherit the global setting,
	 * 0 = never idle this server out. */
	idle_timeout_s: number | null;
	/** Startup deadline in seconds for setup and for readiness (each, per attempt);
	 * null = inherit MCPE_START_TIMEOUT_S. */
	start_timeout_s: number | null;
	/** Deadline in seconds for a repository checkout + post-clone build; null = inherit
	 * MCPE_REPO_BUILD_TIMEOUT_S. */
	repo_build_timeout_s: number | null;
	/** Health check (one form, both optional): a tool called through the server with
	 * these arguments, or — npx/uvx/command only — a shell command run like the setup
	 * script. Runs at readiness (a failure fails the start attempt) and, when
	 * `health_check_interval_s` is set, periodically while running (a failure marks the
	 * server unhealthy until a check passes). All null = no check. */
	health_check_tool: string | null;
	health_check_arguments: Record<string, unknown> | null;
	health_check_command: string | null;
	health_check_interval_s: number | null;
	/** Whether GET /servers/{id}/mcpb would produce a bundle — the backend's
	 * eligibility verdict, so the UI carries no mirrored rule. */
	mcpb_exportable: boolean;
	/** Upstream tool names hidden from every exposed surface (MCP list/call, REST,
	 * groups). Empty = expose every discovered tool (the default). A hidden tool no
	 * longer appears in `tools` (it drops out of discovery), so the UI unions this
	 * list back in to keep it togglable. */
	disabled_tools: string[];
	/** Upstream tool name -> replacement name/description. Empty = every tool is served
	 * as the upstream declares it. Because `tools` holds what clients actually see, a
	 * renamed tool is discovered under its NEW name — the UI maps it back through here. */
	tool_overrides: Record<string, ToolOverride>;
	/** Rewrite a legacy `$schema` dialect (draft-07, …) on every tool's parameters/output
	 * schema to 2020-12 before advertising it, so a strict client stops refusing every
	 * tool this server declares (issue #123). Opt-in; default false. */
	normalize_schema_dialect: boolean;
	/** Stdio runners: forward the child's roots/sampling/elicitation requests to the
	 * calling client, serving one request at a time. Default false refuses them, since one
	 * child serves every client (issue #143). Ignored for `remote`. */
	serialize_client_requests: boolean;
	/** Stdio runners with `serialize_client_requests`: append what the child wrote to
	 * stderr during a failed tool call to its error result (issue #227). Default false. */
	attach_stderr_on_error: boolean;
	config_hash: string;
	source: string;
	tools: ServerTool[];
}

/**
 * The operator's relabelling of one upstream tool (issue #112), keyed by the tool's
 * UPSTREAM name. Both fields are optional and independent — an unset field keeps what
 * the upstream declares. A renamed tool answers to its new name only.
 */
export interface ToolOverride {
	name?: string;
	description?: string;
	/** Extra names that call this tool without being listed (e.g. an old name). */
	aliases?: string[];
}

// Request body for POST /api/servers. PATCH accepts any subset of these
// fields except `enabled` (see ServerUpdate).
export interface ServerCreate {
	name: string;
	runner: Runner;
	command: string;
	args: string[];
	/** Docker runner only: extra `docker run` options placed before the image.
	 * Forbidden options (-d, -e/--env/--env-file, the reserved reaping label, '--')
	 * are rejected with a 400; forced [] for non-docker runners server-side. */
	run_args?: string[];
	setup_script?: string;
	/** Local runners: launch from a checkout of this git repository ('' clears it). */
	repo_url?: string;
	/** Branch, tag or commit to check out ('' = the default branch). */
	repo_ref?: string;
	/** Runs in the checkout when the commit or this script changes (install + build). */
	post_clone_script?: string;
	/** openapi runner only: the document itself (JSON/YAML), with `command` ''. */
	openapi_document?: string;
	/** graphql runner only: the schema (SDL or introspection JSON); `command` stays the
	 * endpoint. '' = introspect, or use the schema URL in `args`. */
	graphql_schema?: string;
	env: Record<string, string>;
	/** Keys of `env` stored encrypted and never returned. Omitted on a PATCH = unchanged. */
	secret_env?: string[];
	cwd?: string | null;
	/** uvx runner only: launch with the Python mcp SDK pinned below 2.0
	 * (`uvx --with "mcp<2" …`) for servers not yet compatible with the 2.x line.
	 * Forced false for every other runner server-side. */
	pin_mcp1?: boolean;
	mcp_http?: boolean;
	rest_openapi?: boolean;
	auth_provider?: ServerAuthProvider;
	/** Remote runner: authenticate upstream via OAuth (forced off for other runners). */
	oauth?: boolean;
	oauth_scopes?: string;
	oauth_client_id?: string | null;
	oauth_client_secret?: string | null;
	/** Client identity for sign-ins ('inherit' = follow the instance-wide setting). */
	oauth_client_mode?: ServerOauthClientMode;
	/** Idle quiescence override in seconds (null = inherit, 0 = never idle). */
	idle_timeout_s?: number | null;
	/** Startup deadlines in seconds, 1..86400 (null = inherit the instance default). */
	start_timeout_s?: number | null;
	repo_build_timeout_s?: number | null;
	/** Health check: a tool call (+ arguments) or a shell command (local runners), not
	 * both; interval in seconds ≥ 10 (null = readiness only). null clears a field. */
	health_check_tool?: string | null;
	health_check_arguments?: Record<string, unknown> | null;
	health_check_command?: string | null;
	health_check_interval_s?: number | null;
	/** Upstream tool names to hide from every exposed surface. [] re-exposes all. */
	disabled_tools?: string[];
	/** Upstream tool name -> replacement name/description. Replaces the whole map;
	 * {} restores every tool's upstream labels. */
	tool_overrides?: Record<string, ToolOverride>;
	/** Rewrite a legacy `$schema` dialect (draft-07, …) on every tool's parameters/output
	 * schema to 2020-12 before advertising it. Forced false unless set (issue #123). */
	normalize_schema_dialect?: boolean;
	/** Stdio runners: forward the child's roots/sampling/elicitation requests to the
	 * calling client, one request at a time (issue #143). Ignored for `remote`. */
	serialize_client_requests?: boolean;
	/** Append the child's stderr to a failed tool call's result (issue #227). Needs
	 * `serialize_client_requests`; refused for `remote`/`openapi`. */
	attach_stderr_on_error?: boolean;
	enabled?: boolean;
	/** Provenance. Only a `catalog:<id>` value is honored server-side (a registry install). */
	source?: string | null;
}

/**
 * PATCH /api/servers/{id} accepts any subset of the create fields except `enabled`,
 * plus an optional `slug` rename. Changing the slug re-points the server's public
 * URLs — clients referencing the old slug must be updated.
 */
export type ServerUpdate = Partial<Omit<ServerCreate, 'enabled'>> & {
	slug?: string;
	/** Admin-only: reassign the owning user (null = admin-owned). Reassigning
	 * revokes the former owner's data-plane tokens for this server. */
	owner_id?: string | null;
};

/** A single entry the importer declined to create, with a human reason. */
export interface ImportSkipped {
	name: string;
	reason: string;
}

/** Non-fatal notes for a created (disabled) server — e.g. docker run options the hardened
 *  runner dropped (mount, --network none, --env-file) the operator should see before enabling. */
export interface ImportWarning {
	name: string;
	warnings: string[];
}

/** Result of POST /api/servers/import. */
export interface ImportResult {
	created: ServerSummary[];
	skipped: ImportSkipped[];
	warnings?: ImportWarning[];
}

/** Shape of one entry in a standard `mcpServers` map. */
export interface McpServerEntry {
	command?: string;
	args?: string[];
	env?: Record<string, string>;
	// Remote-style entries: the backend imports these as proxied "remote" servers.
	url?: string;
	httpUrl?: string; // Gemini CLI's Streamable-HTTP shape (alias for a streamable-http url)
	type?: string;
	transport?: string; // alias the backend accepts in place of `type`
	headers?: Record<string, string>;
}

export interface HealthResponse {
	status: string;
	version: string;
}

// ---- Catalog (browse upstream MCP directories + install) --------------------

/** An upstream directory we can browse. `auto` derives a runnable command;
 * `manual` is discovery-only (the operator fills in the command). */
export interface CatalogSource {
	id: string;
	label: string;
	install_support: 'auto' | 'manual';
	/** Set when the directory's license requires a visible credit on the page and a
	 * link from each listing (its `web_url`) back to the directory. */
	attribution_url: string | null;
}

/** One browse-view row, normalized across sources (GET /api/catalog/servers). */
export interface CatalogServer {
	source: string;
	/** Opaque per-source key used to fetch detail. */
	id: string;
	name: string;
	title: string;
	description: string;
	version: string | null;
	status: string;
	registry_types: string[];
	/** At least one stdio package maps to a supported runner (npm/pypi). */
	installable: boolean;
	/** Provider assessment of tool-definition quality on a 0–5 scale. */
	quality_score?: number | null;
	repository_url: string | null;
	web_url: string | null;
}

export interface CatalogList {
	source: string;
	servers: CatalogServer[];
	next_cursor: string | null;
}

/** A server's selectable versions, latest first (empty for sources without versions). */
export interface CatalogVersions {
	versions: string[];
}

/** A reviewable, ServerCreate-shaped install draft for one package. */
export interface CatalogDraft {
	package_index: number;
	registry_type: string;
	identifier: string;
	version: string | null;
	runner: Runner | null;
	command: string;
	args: string[];
	env: Record<string, string>;
	installable: boolean;
	/** Why this draft isn't auto-installable, if so. */
	reason: string | null;
	/** Required/secret values the operator must fill in before starting. */
	warnings: string[];
	/** A repository install: the checkout and its detected build steps ('' otherwise). */
	repo_url: string;
	repo_ref: string;
	post_clone_script: string;
}

export interface CatalogRemote {
	type: string;
	url: string;
	/** Prefilled upstream auth headers (required ones scaffolded, possibly empty). */
	headers: Record<string, string>;
	/** Required/secret/placeholder headers or a templated URL the operator must fix. */
	warnings: string[];
}

export interface CatalogServerMeta {
	name: string;
	title: string;
	description: string;
	version: string | null;
	status: string;
	repository_url: string | null;
	web_url: string | null;
}

export interface CatalogDetail {
	source: string;
	/** Source has no launch spec; the operator completes the form by hand. */
	manual_install: boolean;
	notes: string[];
	server: CatalogServerMeta;
	drafts: CatalogDraft[];
	remotes: CatalogRemote[];
}

// ---- Auth & settings (M5) ---------------------------------------------------

/** How the server socket is bound. `expose` enforces the Host/Origin allowlist. */
export type BindMode = 'local' | 'expose';

/** Auth provider for the *global default* and per-server `inherit` resolution. */
export type AuthProvider = 'none' | 'bearer' | 'oauth';

/** Per-server auth selector: `inherit` resolves to the global default. */
export type ServerAuthProvider = 'inherit' | 'none' | 'bearer' | 'oauth';

/** Control-plane auth enforcement: `auto` requires a token only when exposed,
 * `always` requires one even on loopback. */
export type ControlPlaneAuth = 'auto' | 'always';

/** How upstream-OAuth sign-ins identify this instance when no static client id is
 * set: 'auto' self-probes the CIMD client-metadata document and falls back to DCR
 * when it isn't publicly fetchable; 'cimd' / 'dcr' pin the choice, probe-free. */
export type UpstreamOauthClientMode = 'auto' | 'cimd' | 'dcr';

/** Per-server override of the above; 'inherit' follows the instance-wide setting. */
export type ServerOauthClientMode = 'inherit' | UpstreamOauthClientMode;

/** Shape of GET/PATCH /api/settings. */
export interface PublicUrlCheck {
	url: string;
	status: 'unchecked' | 'reachable' | 'unreachable' | 'not_https';
	reason: string;
	checked_at: string | null;
}

export interface SettingsInfo {
	public_base_url?: string;
	public_url_check?: PublicUrlCheck | null;
	bind_mode: BindMode;
	allowed_hosts: string[];
	default_auth_provider: AuthProvider;
	control_plane_auth: ControlPlaneAuth;
	/** Allow private-IP-literal Hosts from a LAN peer (self-hosted box access).
	 * Rebinding-safe; turns control-plane `auto` enforcement on while enabled. */
	allow_private_lan: boolean;
	/** Enable the docker runner (launch MCP servers packaged as Docker/OCI images).
	 * OFF by default and root-equivalent — it runs arbitrary images on the mounted
	 * Docker daemon. Gates docker-server enable/start and OCI catalog installs. */
	docker_runner: boolean;
	/** External authorization-server discovery URL for inbound OAuth. */
	oauth_config_url: string;
	/** Required JWT audience for inbound OAuth access tokens. */
	oauth_audience: string;
	/** Optional token identities allowed to use OAuth-protected endpoints. */
	oauth_allowed_subjects: string[];
	/** Also accept local mcpe_ bearer tokens on OAuth-protected endpoints. */
	oauth_accept_bearer: boolean;
	/** What a provider token that resolves to a Member reaches: own servers plus the allowlist, or own servers only. */
	oauth_member_access: 'additive' | 'owner_only';
	/** Scopes advertised in RFC 9728 protected-resource metadata. */
	oauth_scopes: string[];
	/** Default idle quiescence in seconds for servers set to inherit (0 = off). */
	idle_timeout_s: number;
	/** How long per-server / per-tool usage counters are kept, in days (0 = forever).
	 * A usage view never reaches further back than this. */
	usage_retention_days: number;
	/** Upstream-OAuth client identity: probed CIMD with DCR fallback, or an explicit pick. */
	upstream_oauth_client_mode: UpstreamOauthClientMode;
	/** The built-in mcpelevator MCP server's global switch (that server's `enabled`). */
	control_mcp: boolean;
	/** Single sign-on through one OpenID Connect provider. */
	oidc_enabled: boolean;
	/** The provider's discovery URL; a bare issuer works. */
	oidc_discovery_url: string;
	oidc_client_id: string;
	/** Write-only: `<hidden>` when one is configured, '' when none. Send `<hidden>`
	 * back to keep it, '' to clear it. */
	oidc_client_secret: string;
	/** The sign-in button's label. */
	oidc_label: string;
	/** Scopes requested beyond `openid email profile`. */
	oidc_scopes: string[];
	/** The ID token claim that names the user. */
	oidc_identity_claim: OidcIdentityClaim;
	/** Entra ID tenant GUIDs allowed to sign in through a multi-tenant issuer. */
	oidc_allowed_tenants: string[];
	/** With the email identity claim, refuse an unverified email. */
	oidc_require_verified_email: boolean;
	/** The claim holding the person's groups: a literal key first, then a dotted path. */
	oidc_groups_claim: string;
	/** Non-empty: only members of one of these groups may sign in. */
	oidc_allowed_groups: string[];
	/** Non-empty: each sign-in sets the role from these groups, and locks it. */
	oidc_admin_groups: string[];
	/** Non-empty: each sign-in sets the local-runner permission from these, and locks it. */
	oidc_local_runner_groups: string[];
	/** Non-empty: only these verified email domains (or Google `hd`) may sign in. */
	oidc_allowed_domains: string[];
	/** On: a sign-in that matches no user creates one (a Member, local runners off). */
	oidc_provisioning: boolean;
	/** Hard cap on a Sign-in session, in seconds (300 to 2592000). */
	oidc_session_max_age_s: number;
	/** Read-only: the redirect URI to register at the provider. */
	oidc_redirect_uri: string;
	/** Read-only: the SCIM base URL for the provider's provisioning client. */
	scim_base_url: string;
}

export type OidcIdentityClaim = 'email' | 'preferred_username' | 'sub';

/** A group's members: the wildcard "*" (every registered server, present and
 * future) or an explicit, ordered list of server ids. */
export type GroupMembers = '*' | string[];

/** A named group served at /g/<name>/mcp (GET/PUT /api/groups). */
export interface GroupInfo {
	name: string;
	members: GroupMembers;
	/** Read-only, derived by the backend: the copyable /g/<name>/mcp URL. */
	url: string;
}

/** Result of POST /api/groups/{name}/restart. A group owns no process of its own, so
 * restarting it restarts each ENABLED member. `skipped` carries the members with no
 * bridge to bounce (disabled before or during the batch) and `failed` those whose
 * teardown raised — reported rather than aborting the rest. All three hold server ids. */
/** POST /api/servers/{id}/cache/clear: what the clear freed, and the server after it
 *  (an enabled one is restarted, so it reads as a queued start). */
export interface CacheClearResult {
	freed_bytes: number;
	restarted: boolean;
	server: ServerSummary;
}

export interface GroupRestartResult {
	name: string;
	restarted: string[];
	skipped: string[];
	/** Absent on a backend older than this field; treat as empty. */
	failed?: string[];
}

/** The authenticated principal. `id` is null for the synthetic admins
 * (enforcement off / MCPE_ADMIN_TOKEN / a pre-multi-user control token). */
export interface AuthUser {
	id: string | null;
	name: string;
	role: 'admin' | 'member';
	/** May this user configure servers that execute code on the box (npx/uvx/command/docker)? */
	local_runners: boolean;
	/** Has this user a Linked identity (signed in through SSO at least once)? */
	linked: boolean;
}

/** Direct server configuration and attention counts visible to this principal. */
export interface FirstClientSetup {
	server_id: string | null;
	started: boolean;
}

export interface ShellSummary {
	first_client_setup?: FirstClientSetup;
	token_count: number;
	user_count?: number;
	off_host_allowed: boolean;
	attention: number;
	no_auth: number;
	/** Number of registered groups, available to admins. */
	group_count?: number;
}

/** Shape of GET /api/auth/status — the SPA polls this to decide whether to show login. */
export interface AuthStatus {
	enforced: boolean;
	authenticated: boolean;
	/** The request's principal; present even when `authenticated` is false with
	 * enforcement off (the synthetic local admin). Null = no principal. */
	user: AuthUser | null;
	/** SSO sign-in, when an identity provider is configured and on. */
	sso: { enabled: boolean; label: string } | null;
	/** The `X-MCPE-CSRF` value for this browser's Sign-in session; null without one. */
	csrf: string | null;
}

/** A control-plane user (admin-only surface, GET /api/users). */
export interface UserInfo {
	id: string;
	name: string;
	role: 'admin' | 'member';
	local_runners: boolean;
	/** May this user drive the control plane through the built-in mcpelevator MCP server? */
	control_mcp: boolean;
	servers_count: number;
	tokens_count: number;
	created_at: string;
	/** Issuer of the user's Linked identity (SSO), null when they have none. */
	linked_issuer: string | null;
	/** How many identities an unlink blocked from matching this user by name again. */
	blocked_identities_count: number;
	/** False for a Deactivated user: no credential works and SSO sign-in is refused. */
	active: boolean;
	/** Fields the identity provider's groups set at sign-in; PATCH refuses them. */
	managed: { role: boolean; local_runners: boolean };
}

/** Response of POST /api/users/{id}/credentials — the login token, plaintext exactly once. */
export interface UserCredential {
	token_id: string;
	token: string;
	prefix: string;
}

/** A bearer access token, listed by prefix only (the plaintext is never re-shown). */
export interface TokenInfo {
	id: string;
	name: string;
	prefix: string;
	/** `'all'` = every bearer-protected server; a server id = that one server; `'control'` = a control-plane admin token. */
	scope: string;
	/** Owning user (null for tokens minted before multi-user / by synthetic admins). */
	user_id: string | null;
	user_name: string | null;
	created_at: string;
}

/**
 * Response of POST /api/tokens. Identical to `TokenInfo` but additionally
 * carries the full plaintext `token` — returned exactly once, on creation.
 */
export type TokenCreated = TokenInfo & { token: string };

/** What a secret env value (or header) reads as. Sent back, it keeps the stored value. */
export const HIDDEN_ENV = '<hidden>';

/** POST /api/graphql/preview: what a graphql server would serve, before it's saved. */
export interface GraphqlPreview {
	/** Query field names: one tool each. */
	queries: string[];
	/** Mutation field names: one tool each. */
	mutations: string[];
	/** Subscription fields, which aren't served. */
	subscriptions: number;
	/** Why the schema couldn't be read (introspection off, auth needed, invalid). */
	error: string | null;
}

/** POST /api/openapi/preview: what an openapi server would call, before it's saved. */
export interface OpenapiPreview {
	/** The document's first `servers` entry, resolved. Null when it can't be read. */
	base_url: string | null;
	title: string;
	operations: number;
	error: string | null;
}
