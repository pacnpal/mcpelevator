"""API request/response models (the control-plane contract the SPA depends on)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Optional

from typing import Union

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, model_serializer

# The auth providers a server may select. Constrained here so a malformed value
# (e.g. "bearer " / "Bearer") is rejected at the API boundary with a 422 rather
# than silently stored and then failed-closed at request time.
AuthProvider = Literal["inherit", "none", "bearer", "oauth"]

# Per-server upstream-OAuth client identity: 'inherit' defers to the
# `upstream_oauth_client_mode` runtime setting; the rest pin it for this server
# ('auto' = self-probe CIMD with DCR fallback, 'cimd'/'dcr' = explicit, probe-free).
OauthClientMode = Literal["inherit", "auto", "cimd", "dcr"]
EffectiveAuthProvider = Literal["none", "bearer", "oauth"]
StartupPhase = Literal[
    "queued", "checkout", "setup", "bridge", "readiness", "health", "retry_wait"
]
StartupFloor = Literal["checkout", "setup", "bridge", "readiness", "health", "ready"]


class Transports(BaseModel):
    mcp_http: bool
    rest_openapi: bool


class Urls(BaseModel):
    mcp: Optional[str] = None
    rest: Optional[str] = None


class StartupStatus(BaseModel):
    phase: StartupPhase
    floors: list[StartupFloor]
    attempt: int
    max_attempts: int
    activation_started_at: datetime
    deadline_at: Optional[datetime] = None
    next_retry_at: Optional[datetime] = None
    message: Optional[str] = None


class ToolOverride(BaseModel):
    """The operator's relabelling of ONE upstream tool (issue #112). Both fields are
    optional and independent: an unset (or blank) field keeps what the upstream declares.
    Keyed by the upstream tool name wherever this appears.

    Extras are FORBIDDEN. Pydantic's default silently drops an unknown member, and it does
    so BEFORE the request reaches the service normalizer — so without this, a typo'd field
    ("desc") would round-trip as a saved override that does nothing, and the normalizer's
    own unknown-field check (which still guards the non-API callers) could never fire."""

    model_config = ConfigDict(extra="forbid")

    # Replace the tool's name. Validated server-side (<=64 chars of [A-Za-z0-9_.-]) because
    # the name has to survive as a REST path segment and a model-facing function name.
    name: Optional[StrictStr] = None
    # Replace the tool's description — the text the model actually reads.
    description: Optional[StrictStr] = None
    # Extra names that call this tool without being listed: an old name keeps working
    # after a rename (upstream's or the operator's). Same name rule as `name`, at most 16.
    aliases: Optional[list[StrictStr]] = Field(
        default=None,
        description=(
            "Extra names that call this tool but never appear in tools/list, e.g. a "
            "tool's old name after it was renamed. Up to 16, each up to 64 letters, "
            "digits, '_', '.' or '-'; a name another tool already answers to is refused."
        ),
    )

    @model_serializer
    def _sparse(self) -> dict[str, Any]:
        """Serialize only the fields that are actually set.

        Storage is sparse — the normalizer drops blank and absent fields — so an override
        of one field is stored as ``{"name": …}``. Without this, coercing that back through
        this model would materialize the other field and echo it as an explicit
        ``"description": null``, which is neither what's stored nor what the SPA's
        ``string | undefined`` contract describes. One rule, on the model that defines the
        shape, so every surface that dumps it (the detail response, the write path's
        ``model_dump()``) agrees with what the normalizer would store."""
        return {
            field: value
            for field, value in (
                ("name", self.name),
                ("description", self.description),
                ("aliases", self.aliases),
            )
            if value is not None
        }


class ServerSummary(BaseModel):
    id: str
    slug: str
    name: str
    runner: str
    enabled: bool
    state: str
    transports: Transports
    urls: Urls
    auth: EffectiveAuthProvider = "none"  # effective auth (per-server `inherit` resolved)
    requires_owner_token: bool
    no_auth_when_exposed: bool = False
    accepts_unauthenticated_requests: bool = False
    last_error: Optional[str] = None
    pid: Optional[int] = None
    port: Optional[int] = None
    tools_count: int = 0
    # The discovered tools' exposed names (after hiding and renames), for dashboard search.
    tool_names: list[str] = []
    startup_status: Optional[StartupStatus] = None
    # Ownership (multi-user): None = admin-owned. owner_name is denormalized so
    # the admin dashboard can label rows without a second fetch.
    owner_id: Optional[str] = None
    owner_name: Optional[str] = None


class ListedServer(ServerSummary):
    can_start: bool


class OAuthStatus(BaseModel):
    """Upstream-OAuth state for a remote server, surfaced so the UI can prompt the
    operator to authenticate (and warn when a re-auth is due)."""

    enabled: bool = False  # is this server configured to authenticate upstream via OAuth?
    authenticated: bool = False  # are tokens currently stored?
    needs_auth: bool = False  # OAuth is on but no tokens yet — the operator must connect
    expires_at: Optional[float] = None  # access-token expiry (unix seconds), if known
    has_refresh_token: bool = False  # a refresh token exists (silent renewal until it lapses)


class ToolCallRequest(BaseModel):
    """Playground invocation of one tool on a running server's bridge."""

    arguments: dict = {}
    comparison_scope: str | None = Field(default=None, max_length=64)
    # Per-call wall clock in seconds; bounded so a hung upstream can't pin the
    # control plane worker forever.
    timeout_s: float = 60.0


class ToolCallResult(BaseModel):
    """MCP semantics mirrored over the control plane: ``is_error`` carries a tool's
    own failure (the transport succeeded), matching CallToolResult.is_error."""

    is_error: bool = False
    # Raw MCP content blocks (model_dump of TextContent / ImageContent / …) so the
    # UI can render text and fall back to JSON for anything else.
    content: list[dict] = []
    structured_content: Optional[dict] = None
    duration_ms: int = 0


# ---- Usage (per-server / per-tool call counters) -----------------------------


class ToolUsage(BaseModel):
    """One tool's calls inside the requested window."""

    tool: str
    calls: int
    # When the last of those calls was FLUSHED. The recorder batches, so this can
    # differ from the exact call time by up to one flush interval.
    last_call_at: datetime


class UsagePoint(BaseModel):
    """One bucket of the series. Present even when quiet, so a chart can render
    the window without filling gaps itself."""

    bucket: datetime
    # Tool invocations in this bucket.
    calls: int = 0
    # Data-plane traffic that wasn't a tool call (initialize, tools/list, the SSE
    # GET). Separated so "connected but never called a tool" is legible.
    other: int = 0


class ServerUsage(BaseModel):
    """Usage for one server over a trailing window.

    Counts and a last-written timestamp — never arguments or results. The window
    reaches back no further than ``usage_retention_days`` has kept buckets."""

    server_id: str
    since: datetime
    # Width of each series bucket: 3600 (hourly) for short windows, 86400 (daily)
    # for longer ones. The client renders whatever it is handed.
    bucket_seconds: int
    tool_calls: int
    other_requests: int
    last_call_at: Optional[datetime] = None
    tools: list[ToolUsage] = []
    series: list[UsagePoint] = []


class UsageServerRow(BaseModel):
    """One server's totals in the instance-wide view. Present even at zero — "which
    of my servers is nothing using?" is half of what that view answers."""

    server_id: str
    slug: str
    name: str
    tool_calls: int
    other_requests: int
    last_call_at: Optional[datetime] = None
    # Distinct tools called in the window, against how many the server currently
    # exposes (0 while it isn't running — nothing has been discovered).
    tools_called: int = 0
    tools_known: int = 0


class UsageToolRow(BaseModel):
    """One tool's calls in the instance-wide view, carrying the server it belongs
    to. A discovered tool nothing called appears at ``calls: 0``; a tool called
    under a name its server no longer exposes appears with ``known: false``."""

    server_id: str
    slug: str
    tool: str
    calls: int
    last_call_at: Optional[datetime] = None
    known: bool = True


class UsageBand(BaseModel):
    """One server's call series inside the split-by-server view.

    ``points`` is aligned index-for-index with ``InstanceUsage.series`` — the
    timestamps live there and aren't repeated per band. ``server_id`` is null on
    the single "Other" band that the servers past the top few fold into."""

    server_id: Optional[str] = None
    slug: str
    name: str
    points: list[int] = []


class UsageHour(BaseModel):
    """Tool calls in one UTC hour. Always hourly whatever width the main series
    was rolled up to, and SPARSE — quiet hours are absent, not zero rows."""

    bucket: datetime
    calls: int


class UnhealthyOnset(BaseModel):
    first_at: datetime
    count: int


class InstanceUsage(BaseModel):
    """Usage across every server the caller can see (admins: all of them).

    The listings are returned whole rather than pre-filtered: they are bounded by
    servers x tools, and a dashboard that filters and sorts in the browser answers
    instantly instead of round-tripping per keystroke."""

    since: datetime
    bucket_seconds: int
    tool_calls: int
    other_requests: int
    last_call_at: Optional[datetime] = None
    # Servers with any traffic at all in the window, out of len(servers).
    active_servers: int = 0
    unhealthy_onsets: list[UnhealthyOnset] | None = None
    servers: list[UsageServerRow] = []
    tools: list[UsageToolRow] = []
    series: list[UsagePoint] = []
    # The same window split by server, for the per-server view.
    series_by_server: list[UsageBand] = []
    # Hourly call counts for an activity-by-hour view, in UTC for the client to
    # re-bucket locally.
    hourly: list[UsageHour] = []


class PublicUrlCheck(BaseModel):
    url: str
    status: Literal["unchecked", "reachable", "unreachable", "not_https"]
    reason: str = ""
    checked_at: datetime | None = None


class ServerDetail(ServerSummary):
    public_url_check: PublicUrlCheck | None = None
    execution: Literal["detached", "plugin-backed"] | None = None
    missing_bindings: list[str] = []
    command: str
    args: list[str] = []
    # docker runner only: extra `docker run` options placed before the image
    # (e.g. --name, --shm-size=1g). Always [] for other runners.
    run_args: list[str] = []
    # A secret value (app.sealed) reads "<hidden>"; send "<hidden>" back to keep it.
    env: dict[str, str] = {}
    # The env keys (or headers, for remote/openapi/graphql) whose values are secret.
    secret_env: list[str] = []
    cwd: Optional[str] = None
    setup_script: str = ""
    # Local runners: launch from a git checkout mcpelevator manages (app.runners.repo).
    # Blank repo_url = none. See ServerCreate.
    repo_url: str = ""
    repo_ref: str = ""
    post_clone_script: str = ""
    # openapi runner only: the pasted/uploaded document, returned only for
    # ``?include_document=true`` (a blank ``command`` says one is stored either way).
    openapi_document: str = ""
    # graphql runner only: the pasted/uploaded schema, likewise only with
    # ``?include_document=true``.
    graphql_schema: str = ""
    # Whether an openapi document / graphql schema is stored, so a view that leaves the
    # document itself out can still say where the tools come from.
    document_stored: bool = False
    # uvx runner only: the mcp<2 SDK compatibility pin. Always false elsewhere.
    pin_mcp1: bool = False
    auth_provider: str = "inherit"
    oauth: bool = False
    oauth_scopes: str = ""
    oauth_client_id: Optional[str] = None
    # The client secret is write-only: accepted on create/patch but never echoed back
    # (this response is polled by the UI), so only its presence is exposed.
    oauth_has_client_secret: bool = False
    # Client identity for sign-ins: inherit the runtime setting, or a per-server pick.
    oauth_client_mode: OauthClientMode = "inherit"
    oauth_status: OAuthStatus = OAuthStatus()
    # Idle quiescence: None = inherit the global `idle_timeout_s` setting; 0 = never.
    idle_timeout_s: Optional[int] = None
    # Startup deadlines (seconds): None = inherit MCPE_START_TIMEOUT_S /
    # MCPE_REPO_BUILD_TIMEOUT_S.
    start_timeout_s: Optional[int] = None
    repo_build_timeout_s: Optional[int] = None
    # Health check (issue #225): a tool call or (local runners) a shell command, run at
    # readiness and, with an interval, periodically. All null = no check. See ServerCreate.
    health_check_tool: Optional[str] = None
    health_check_arguments: Optional[dict] = None
    health_check_command: Optional[str] = None
    health_check_interval_s: Optional[int] = None
    # Upstream tool names hidden from every exposed surface. Empty = expose all (default).
    disabled_tools: list[str] = []
    # Upstream tool name -> replacement name/description. Empty = serve tools as declared.
    tool_overrides: dict[str, ToolOverride] = {}
    # Rewrite a legacy `$schema` dialect (draft-07, …) on every tool's schema to 2020-12
    # before advertising it, so a strict client stops refusing every tool this server
    # declares. Opt-in; default false leaves the upstream's declared dialect untouched.
    normalize_schema_dialect: bool = False
    # Stdio runners: forward the child's roots/sampling/elicitation requests to the calling
    # client, serving one request at a time (issue #143). Default false refuses them.
    serialize_client_requests: bool = False
    # Stdio runners with serialize_client_requests: append the child's stderr from a failed
    # tool call's window to its error result (issue #227). Default false.
    attach_stderr_on_error: bool = False
    config_hash: str = ""
    source: str = "manual"
    # Whether GET /servers/{id}/mcpb would produce a bundle (app.mcpb.exportable);
    # the UI shows the download only when true, with no mirrored eligibility rule.
    mcpb_exportable: bool = False
    tools: list[dict] = []


class ServerCreate(BaseModel):
    name: str
    runner: str = "npx"
    command: str
    args: list[str] = []
    # docker runner only: extra `docker run` options placed before the image. A
    # forbidden option (-d, -e/--env/--env-file, the reserved reaping label, '--')
    # is a 400; the value is forced [] for non-docker runners server-side.
    run_args: list[str] = []
    env: dict[str, str] = {}
    # Keys of ``env`` whose values are secret: stored encrypted, never returned (app.sealed).
    secret_env: list[StrictStr] = []
    cwd: Optional[str] = None
    setup_script: str = ""
    # Local runners only (npx/uvx/command): launch from a git checkout of this repository,
    # cloned into <data_dir>/repos/<id> and re-fetched at repo_ref (branch/tag/commit; blank
    # = default branch) on each activation. post_clone_script runs in the checkout when the
    # commit or the script changed (install + build); the command then runs with the
    # checkout as its working directory (a relative cwd is taken inside it). GitHub
    # shorthand (owner/repo) and page URLs (…/tree/<ref>) are canonicalized server-side.
    repo_url: str = ""
    repo_ref: str = ""
    post_clone_script: str = ""
    # openapi runner only: the OpenAPI 3 document itself (JSON or YAML), for an API whose
    # spec isn't at a URL (then leave ``command`` blank). Forced "" for other runners.
    openapi_document: str = ""
    # graphql runner only: the API's schema, SDL or an introspection result, for an API
    # with introspection off (``command`` stays the endpoint). Forced "" for other runners.
    graphql_schema: str = ""
    # uvx runner only: launch with the Python mcp SDK pinned below 2.0
    # (`uvx --with "mcp<2" …`) for servers not yet compatible with the 2.x line.
    # Forced false for every other runner server-side.
    pin_mcp1: bool = False
    mcp_http: bool = True
    rest_openapi: bool = False
    # Upstream tool names to hide from every exposed surface (empty = expose all).
    # Normalized (trimmed, deduped, sorted) server-side.
    disabled_tools: list[StrictStr] = []
    # Upstream tool name -> replacement name/description (empty = serve as declared).
    tool_overrides: dict[StrictStr, ToolOverride] = {}
    # Rewrite a legacy `$schema` dialect (draft-07, …) on every tool's schema to 2020-12
    # before advertising it (issue #123). Opt-in; default false.
    normalize_schema_dialect: bool = False
    # Stdio runners: forward the child's roots/sampling/elicitation requests to the calling
    # client, serving one request at a time (issue #143). Opt-in; ignored for `remote`.
    serialize_client_requests: bool = False
    # Stdio runners only, and only with serialize_client_requests (refused otherwise):
    # append the child's stderr from a failed tool call to its error result (issue #227).
    attach_stderr_on_error: bool = False
    auth_provider: AuthProvider = "inherit"
    # Upstream OAuth (remote runner only; forced off elsewhere server-side).
    oauth: bool = False
    oauth_scopes: str = ""
    oauth_client_id: Optional[str] = None
    oauth_client_secret: Optional[str] = None
    # Client identity for sign-ins ('inherit' defers to the runtime setting).
    oauth_client_mode: OauthClientMode = "inherit"
    # Idle quiescence: None = inherit the global setting; 0 = never idle out.
    # StrictInt: lax mode coerces a JSON `true` to 1, which would silently
    # configure a one-second shutdown instead of failing validation.
    idle_timeout_s: Optional[StrictInt] = None
    # Startup deadlines in seconds (≥ 1): ``start_timeout_s`` bounds setup and readiness,
    # ``repo_build_timeout_s`` the checkout + post-clone build. None = the instance default.
    start_timeout_s: Optional[StrictInt] = None
    repo_build_timeout_s: Optional[StrictInt] = None
    # Optional health check, one form: ``health_check_tool`` (an exposed tool name, called
    # through the bridge with ``health_check_arguments``; fails on an error result) or
    # ``health_check_command`` (npx/uvx/command only: a shell command run like the setup
    # script, with the server's env and cwd; fails on a non-zero exit). It runs once the
    # server answers, inside the startup deadline (a failure fails the attempt), and every
    # ``health_check_interval_s`` seconds (≥ 10; null = at startup only) while it runs,
    # where a failure marks it unhealthy until a check passes. Never counted as usage.
    health_check_tool: Optional[StrictStr] = None
    health_check_arguments: Optional[dict] = None
    health_check_command: Optional[StrictStr] = None
    health_check_interval_s: Optional[StrictInt] = None
    enabled: bool = False
    # Provenance. Only a "catalog:<id>" (registry install) or "github:<owner>/<repo>"
    # (repository install) value is honored; anything else falls back to "manual"
    # server-side. See servers.create_server.
    source: Optional[str] = None


class ServerUpdate(BaseModel):
    name: Optional[str] = None
    # Changing the slug re-points the server's public /s/<slug>/ URLs; clients that
    # reference the old slug must be re-pointed. Normalized + uniqueness-checked
    # server-side (a reserved word or a slug in use by another server is a 400).
    slug: Optional[str] = None
    runner: Optional[str] = None
    command: Optional[str] = None
    args: Optional[list[str]] = None
    run_args: Optional[list[str]] = None
    # A secret value of "<hidden>" keeps the stored one; anything else replaces it.
    env: Optional[dict[str, str]] = None
    # The secret keys of ``env``. Omitted (null) = each key keeps its current secrecy.
    # A kept secret survives any other change; making one visible needs a new value sent.
    secret_env: Optional[list[StrictStr]] = None
    cwd: Optional[str] = None
    setup_script: Optional[str] = None
    # Omitted (null) = unchanged; send repo_url "" to drop the checkout.
    repo_url: Optional[str] = None
    repo_ref: Optional[str] = None
    post_clone_script: Optional[str] = None
    # openapi runner only. Omitted (null) = unchanged; "" = fetch ``command`` instead.
    openapi_document: Optional[str] = None
    # graphql runner only. Omitted (null) = unchanged; "" = introspect, or use the schema URL.
    graphql_schema: Optional[str] = None
    # uvx runner only: the mcp<2 SDK compatibility pin. Omitted (null) = unchanged.
    pin_mcp1: Optional[bool] = None
    mcp_http: Optional[bool] = None
    rest_openapi: Optional[bool] = None
    # Replace the whole hide list; [] re-exposes every tool. Omitted (null) = unchanged.
    disabled_tools: Optional[list[StrictStr]] = None
    # Replace the whole override map; {} restores every tool's upstream name/description.
    # Omitted (null) = unchanged. A per-tool merge would give no way to clear one entry.
    tool_overrides: Optional[dict[StrictStr, ToolOverride]] = None
    # Omitted (null) = unchanged.
    normalize_schema_dialect: Optional[bool] = None
    # Omitted (null) = unchanged.
    serialize_client_requests: Optional[bool] = None
    # Omitted (null) = unchanged.
    attach_stderr_on_error: Optional[bool] = None
    auth_provider: Optional[AuthProvider] = None
    # StrictBool (unlike mcp_http/rest_openapi above): oauth gates a security-sensitive
    # upstream-auth mode, so a truthy-coerced "yes"/1 must never silently flip it on — the
    # SPA sends a real JSON bool.
    oauth: Optional[StrictBool] = None
    oauth_scopes: Optional[str] = None
    oauth_client_id: Optional[str] = None
    oauth_client_secret: Optional[str] = None
    # None = unchanged; send "inherit" to fall back to the runtime setting.
    oauth_client_mode: Optional[OauthClientMode] = None
    # Nullable like the OAuth client fields: an explicit null means "inherit the
    # global default" and is preserved by the PATCH handler (model_fields_set).
    # StrictInt so a JSON `true` can't lax-coerce to a 1-second shutdown.
    idle_timeout_s: Optional[StrictInt] = None
    # Startup deadlines; an explicit null means "inherit the instance default", like
    # idle_timeout_s.
    start_timeout_s: Optional[StrictInt] = None
    repo_build_timeout_s: Optional[StrictInt] = None
    # Health check; an explicit null clears the field (all null = no check), like the
    # startup deadlines. Outside config_hash: never restarts a running bridge.
    health_check_tool: Optional[StrictStr] = None
    health_check_arguments: Optional[dict] = None
    health_check_command: Optional[StrictStr] = None
    health_check_interval_s: Optional[StrictInt] = None
    # Admin-only reassignment; explicit null = make it admin-owned. Ignored (403)
    # for members. Preserved-on-null like the OAuth client fields.
    owner_id: Optional[str] = None


class ServerClone(BaseModel):
    # Optional label for the copy; defaults server-side to "<source> copy".
    name: Optional[str] = None


class ImportSkipped(BaseModel):
    name: str
    reason: str


class ImportWarning(BaseModel):
    # Non-fatal notes for a created (disabled) server the operator should see before enabling —
    # e.g. a docker `run` option the hardened runner dropped (mount, --network none, --env-file).
    name: str
    warnings: list[str]


class OpenapiPreviewRequest(BaseModel):
    # The document's http(s) URL, or blank with the document itself (JSON/YAML) pasted.
    command: str = ""
    openapi_document: str = ""


class OpenapiPreview(BaseModel):
    # Where calls go when the server has no base URL override: the document's first
    # `servers` entry, resolved against the document's URL. None when it can't be read,
    # with `error` saying why.
    base_url: Optional[str] = None
    title: str = ""
    operations: int = 0
    error: Optional[str] = None


class GraphqlPreviewRequest(BaseModel):
    # The GraphQL endpoint, and where the schema comes from: a schema URL (``args``), the
    # schema itself pasted (``graphql_schema``), or neither (introspect the endpoint).
    command: str = ""
    args: list[str] = []
    graphql_schema: str = ""


class GraphqlPreview(BaseModel):
    # What the server would serve: its query and mutation field names (one tool each),
    # and how many subscription fields it skips. ``error`` says why the schema couldn't
    # be read (introspection off, auth required, not a valid schema).
    queries: list[str] = []
    mutations: list[str] = []
    subscriptions: int = 0
    error: Optional[str] = None


class ImportResult(BaseModel):
    created: list[ServerSummary]
    skipped: list[ImportSkipped]
    warnings: list[ImportWarning] = []


class CacheCleared(BaseModel):
    """``POST /servers/{id}/cache/clear``: what the clear freed, and the server after it
    (an enabled one was restarted, so it reads as a queued start)."""
    freed_bytes: int
    restarted: bool
    server: ServerSummary


ControlPlaneAuthMode = Literal["auto", "always"]

# How upstream-OAuth sign-ins identify this instance when no static client id is set:
# 'auto' self-probes the CIMD document and falls back to DCR when it's gated; 'cimd'
# and 'dcr' make the choice explicit, probe-free (see registry.settings DEFAULTS).
UpstreamOauthClientMode = Literal["auto", "cimd", "dcr"]


class TokenCreate(BaseModel):
    name: str
    # "all" (default) authorizes every bearer-protected server; a server id restricts
    # the token to that one server; "control" mints a control-plane admin token;
    # "scim" opens /scim/v2 and nothing else.
    # Validated in the endpoint (a dangling server id is a 400).
    scope: str = "all"


class TokenInfo(BaseModel):
    id: str
    name: str
    prefix: str
    scope: str
    # Owning user (None for tokens minted before multi-user, by boot, or by a
    # synthetic admin). user_name is denormalized for the admin token table.
    user_id: Optional[str] = None
    user_name: Optional[str] = None
    created_at: datetime


class TokenCreated(TokenInfo):
    token: str  # plaintext — returned exactly once, at creation


class SettingsInfo(BaseModel):
    public_url_check: PublicUrlCheck | None = None
    public_base_url: str = ""
    bind_mode: str
    allowed_hosts: list[str]
    default_auth_provider: str
    control_plane_auth: ControlPlaneAuthMode = "auto"
    allow_private_lan: bool = False
    docker_runner: bool = False
    oauth_config_url: str = ""
    oauth_audience: str = ""
    oauth_allowed_subjects: list[str] = []
    oauth_accept_bearer: bool = False
    oauth_member_access: str = "additive"
    oauth_scopes: list[str] = []
    # Default idle quiescence for servers whose idle_timeout_s is unset (0 = off).
    idle_timeout_s: int = 0
    # How long per-server / per-tool usage counters are kept (0 = forever).
    usage_retention_days: int = 30
    upstream_oauth_client_mode: UpstreamOauthClientMode = "auto"
    # The global switch for the built-in mcpelevator MCP server, which is its row's `enabled`.
    control_mcp: bool = True
    oidc_enabled: bool = False
    oidc_discovery_url: str = ""
    oidc_client_id: str = ""
    # "<hidden>" when a secret is configured, "" when none; never the value.
    oidc_client_secret: str = ""
    oidc_label: str = ""
    oidc_scopes: list[str] = []
    oidc_identity_claim: str = "email"
    oidc_allowed_tenants: list[str] = []
    oidc_require_verified_email: bool = True
    oidc_groups_claim: str = "groups"
    oidc_allowed_groups: list[str] = []
    oidc_admin_groups: list[str] = []
    oidc_local_runner_groups: list[str] = []
    oidc_allowed_domains: list[str] = []
    oidc_provisioning: bool = False
    # Hard cap on a Sign-in session, seconds.
    oidc_session_max_age_s: int = 43200
    # Read-only: the redirect URI to register at the identity provider.
    oidc_redirect_uri: str = ""
    # Read-only: the SCIM base URL to give the identity provider's provisioning client.
    scim_base_url: str = ""


class SettingsUpdate(BaseModel):
    public_base_url: str | None = None
    bind_mode: Optional[str] = None
    allowed_hosts: Optional[list[str]] = None
    default_auth_provider: Optional[str] = None
    control_plane_auth: Optional[ControlPlaneAuthMode] = None
    oauth_config_url: Optional[str] = None
    oauth_audience: Optional[str] = None
    oauth_allowed_subjects: Optional[list[str]] = None
    oauth_accept_bearer: Optional[StrictBool] = None
    # A plain str so the settings writer's check answers a bad value with a 400.
    oauth_member_access: Optional[str] = None
    oauth_scopes: Optional[list[str]] = None
    # StrictBool, not bool: Optional[bool] would coerce "yes"/"true"/1 to True at the
    # API boundary, so the registry's isinstance(bool) invariant would never fire for an
    # API caller. Strict keeps the bool-only contract end to end (the SPA sends a JSON bool).
    allow_private_lan: Optional[StrictBool] = None
    # StrictBool for the same reason — the docker runner is root-equivalent, so a coerced
    # truthy value must never flip it on.
    docker_runner: Optional[StrictBool] = None
    # Global default for idle quiescence in seconds (0 disables it). StrictInt so
    # a JSON `true` can't lax-coerce to a 1-second shutdown.
    idle_timeout_s: Optional[StrictInt] = None
    # Usage-counter retention in days (0 keeps them forever). StrictInt for the same
    # reason as idle_timeout_s — a JSON `true` must not become a 1-day retention.
    usage_retention_days: Optional[StrictInt] = None
    upstream_oauth_client_mode: Optional[UpstreamOauthClientMode] = None
    control_mcp: Optional[StrictBool] = None
    oidc_enabled: Optional[StrictBool] = None
    oidc_discovery_url: Optional[str] = None
    oidc_client_id: Optional[str] = None
    # "<hidden>" keeps the stored secret, "" clears it, anything else replaces it.
    oidc_client_secret: Optional[str] = None
    oidc_label: Optional[str] = None
    oidc_scopes: Optional[list[str]] = None
    # A plain str so the settings writer's 400 names the allowed values.
    oidc_identity_claim: Optional[str] = None
    # Entra tenant GUIDs allowed to sign in through a multi-tenant issuer.
    oidc_allowed_tenants: Optional[list[str]] = None
    oidc_require_verified_email: Optional[StrictBool] = None
    # The claim holding the person's groups: a literal key first, then a dotted path.
    oidc_groups_claim: Optional[str] = None
    # Non-empty: only members of one of these groups may sign in.
    oidc_allowed_groups: Optional[list[str]] = None
    # Non-empty: each sign-in sets the role (admin when in one) and locks it.
    oidc_admin_groups: Optional[list[str]] = None
    # Non-empty: each sign-in sets the local-runner permission and locks it.
    oidc_local_runner_groups: Optional[list[str]] = None
    # Non-empty: only these verified email domains (or Google hd values) may sign in.
    oidc_allowed_domains: Optional[list[str]] = None
    # On: a sign-in that matches no user creates one (a Member, local runners off).
    oidc_provisioning: Optional[StrictBool] = None
    # Hard cap on a Sign-in session in seconds (300 to 2592000). StrictInt like idle_timeout_s.
    oidc_session_max_age_s: Optional[StrictInt] = None


# ---- Groups (the /g/<name> registry) ----------------------------------------

# A group's members: the wildcard "*" (every registered server, present and future)
# or an explicit, ordered list of server ids. StrictStr so a non-string can't slip in.
GroupMembers = Union[Literal["*"], list[StrictStr]]


class GroupInfo(BaseModel):
    name: str
    members: GroupMembers
    # read-only, derived: the copyable /g/<name>/mcp URL
    url: str


class GroupUpsert(BaseModel):
    members: GroupMembers


class GroupRestart(BaseModel):
    """Result of POST /api/groups/{name}/restart — what happened to each member. A group
    is only a bundle of servers, so restarting one restarts each ENABLED member through
    the same per-server primitive. ``skipped`` holds the members with no bridge to bounce
    (disabled at the start, or disabled while the batch ran); ``failed`` holds those whose
    teardown raised — reported rather than aborting the batch, since the members before
    them are already stopped and queued and the caller needs to know which."""

    name: str
    restarted: list[str]
    skipped: list[str]
    failed: list[str] = []


Role = Literal["admin", "member"]


class AuthUser(BaseModel):
    """The authenticated principal, as the SPA sees it. ``id`` is None for the
    synthetic admins (enforcement off / MCPE_ADMIN_TOKEN / a legacy user-less
    control token) — always role=admin, so the UI shows the full surface."""

    id: Optional[str] = None
    name: str
    role: Role
    local_runners: bool = True
    # Does this user have a Linked identity (have they signed in through SSO)?
    linked: bool = False


class SsoInfo(BaseModel):
    """What the login page needs to offer SSO: on, and the button's label."""

    enabled: bool
    label: str


class AuthStatus(BaseModel):
    enforced: bool  # is a control token required right now?
    authenticated: bool  # did this request carry a valid control token?
    user: Optional[AuthUser] = None  # the resolved principal when authenticated
    sso: Optional[SsoInfo] = None  # null when SSO is off
    # The X-MCPE-CSRF value for a request authenticated by a Sign-in session; null otherwise.
    csrf: Optional[str] = None


# ---- Users (multi-user control plane) ---------------------------------------


class UserInfo(BaseModel):
    id: str
    name: str
    role: Role
    local_runners: bool
    # May this user drive the control plane through the built-in mcpelevator MCP server?
    control_mcp: bool = True
    servers_count: int = 0  # servers owned (drives the delete guard in the UI)
    tokens_count: int = 0  # tokens bound to this user (control + data-plane)
    created_at: datetime
    # The issuer of the user's Linked identity, None when they have none.
    linked_issuer: Optional[str] = None
    # How many identities an unlink blocked from matching this user by name again.
    blocked_identities_count: int = 0
    # False for a Deactivated user: no credential works and SSO refuses them.
    active: bool = True
    # Fields provider groups set at sign-in, locked against PATCH: {role, local_runners}.
    managed: dict[str, bool] = {"role": False, "local_runners": False}


class UserCreate(BaseModel):
    name: str
    role: Role = "member"
    # StrictBool: gates code execution on this box — a truthy-coerced value must
    # never silently widen an account (same rationale as docker_runner).
    local_runners: StrictBool = False
    control_mcp: StrictBool = True


class UserUpdate(BaseModel):
    name: Optional[str] = None
    role: Optional[Role] = None
    local_runners: Optional[StrictBool] = None
    control_mcp: Optional[StrictBool] = None
    # False deactivates (ends Sign-in sessions, revokes every token); True reactivates.
    active: Optional[StrictBool] = None


class UserCredential(BaseModel):
    """A freshly minted login (control) token for a user — plaintext exactly once."""

    token_id: str
    token: str
    prefix: str


# ---- Catalog (MCP registry browse + install) --------------------------------


class CatalogSource(BaseModel):
    id: str
    label: str
    # "auto": a runnable command can be derived (npm/pypi); "manual": discovery only,
    # the operator supplies the command in the review form.
    install_support: Literal["auto", "manual"]
    # Set when the directory's license requires a visible credit: the SPA shows it on
    # the page and links each listing (its web_url) back to the directory.
    attribution_url: Optional[str] = None


class CatalogServer(BaseModel):
    """One browse-view row, normalized across upstream directories."""

    source: str
    id: str  # opaque per-source key used to fetch detail
    name: str
    title: str
    description: str = ""
    version: Optional[str] = None
    status: str = "active"
    registry_types: list[str] = []
    installable: bool = False  # at least one stdio package maps to a supported runner
    # Optional provider assessment of tool-definition quality on a 0–5 scale.
    quality_score: Optional[float] = Field(default=None, ge=0, le=5)
    repository_url: Optional[str] = None
    web_url: Optional[str] = None


class CatalogList(BaseModel):
    source: str
    servers: list[CatalogServer]
    next_cursor: Optional[str] = None  # opaque pagination cursor for the next page


class CatalogVersions(BaseModel):
    # A server's selectable versions, latest first. Empty for sources without versions.
    versions: list[str] = []


class CatalogDraft(BaseModel):
    """A reviewable, ServerCreate-shaped install draft for one package."""

    package_index: int
    registry_type: str
    identifier: str = ""
    version: Optional[str] = None
    runner: Optional[str] = None
    command: str = ""
    args: list[str] = []
    env: dict[str, str] = {}
    installable: bool = False
    reason: Optional[str] = None  # why this draft isn't auto-installable, if so
    warnings: list[str] = []  # required/secret values the operator must fill in
    # A repository install (app.catalog.repository): the checkout and its detected build
    # steps, passed through to ServerCreate. Blank for registry packages.
    repo_url: str = ""
    repo_ref: str = ""
    post_clone_script: str = ""


class CatalogRemote(BaseModel):
    type: str
    url: str
    headers: dict[str, str] = {}  # prefilled upstream auth headers (required ones scaffolded)
    warnings: list[str] = []  # required/secret/placeholder headers or a templated URL


class CatalogServerMeta(BaseModel):
    name: str
    title: str
    description: str = ""
    version: Optional[str] = None
    status: str = "active"
    repository_url: Optional[str] = None
    web_url: Optional[str] = None


class CatalogDetail(BaseModel):
    source: str
    manual_install: bool = False  # source has no launch spec; complete the form by hand
    notes: list[str] = []
    server: CatalogServerMeta
    drafts: list[CatalogDraft] = []
    remotes: list[CatalogRemote] = []
