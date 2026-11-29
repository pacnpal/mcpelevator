"""SQLite SSOT schema.

Design note: **desired state** (``Server``) is strictly separated from **observed
runtime state** (``ServerRuntime``). The reconciler owns all writes to runtime;
on boot, runtime rows are treated as stale and re-derived from desired state.

v1 simplification (don't over-engineer): the 1:1 exposure config is folded into
the ``Server`` row (``mcp_http`` / ``rest_openapi`` / ``auth_provider``) rather
than a separate table. A separate table is only needed if exposure becomes 1:N.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import JSON, Column, Index
from sqlmodel import Field, SQLModel


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


# --- enums kept as plain string constants for deterministic SQLite storage ---

RUNNERS = ("npx", "uvx", "command", "docker", "remote", "openapi", "graphql")
# The built-in control-plane server (app.control_mcp): provisioned on boot, exactly one
# row, never creatable through the API, so deliberately NOT in RUNNERS.
BUILTIN_RUNNER = "mcpelevator"
# Control-plane roles. "admin" sees and manages everything; "member" sees only the
# servers/tokens they own. Plain strings (not Enum) for deterministic SQLite storage.
ROLES = ("admin", "member")
# "idle" is an enabled server quiesced by the supervisor after its idle timeout;
# the proxy reactivates it on the next request (wake-on-request).
STATES = ("stopped", "starting", "running", "unhealthy", "failed", "stopping", "idle")


class User(SQLModel, table=True):
    """A control-plane identity. Users don't hold passwords — they hold control
    tokens (``Token.user_id``), minted by an admin and pasted at login, so the
    existing bearer machinery is the whole credential story. ``role`` decides
    reach: an admin sees everything; a member sees only what they own.

    ``local_runners`` gates whether the user may configure servers that execute
    code on this box (npx/uvx/command/docker). Local runners run as the
    mcpelevator process user, so this is an authorization line, NOT an isolation
    boundary — multi-user assumes mutually trusting users (see README Security).
    """

    __tablename__ = "user"

    id: str = Field(primary_key=True)
    name: str
    role: str = "member"  # one of ROLES
    local_runners: bool = True
    # May this user drive the control plane through the built-in mcpelevator MCP
    # server? Admin-set, like local_runners; the global switch is that server's own
    # ``enabled`` flag.
    control_mcp: bool = True
    # False makes a Deactivated user: no credential resolves to them and SSO refuses
    # them, while their record and servers stay. Only an admin or SCIM brings them back.
    active: bool = True
    # The Linked identity: the identity-provider account this user signs in as, by
    # issuer and subject (never by email). Both NULL until the first SSO sign-in.
    oidc_issuer: Optional[str] = None
    oidc_subject: Optional[str] = None
    # Identities an admin unlinked from this user as a wrong match, as
    # [{"issuer": …, "subject": …}]: each is refused a name match onto this user.
    # Nullable: rows predating the column hold NULL, read as [].
    oidc_blocked_identities: Optional[list] = Field(default=None, sa_column=Column(JSON))
    # What SCIM provisioning sent as displayName and externalId, kept only to hand back.
    display_name: Optional[str] = None
    scim_external_id: Optional[str] = None
    # True only for a User SCIM created. SCIM changes nothing but ``active`` on any
    # other User, so a scim token can't rename someone into an identity it controls.
    scim_managed: bool = False
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)

    # One user per Linked identity. SQLite lets the pair repeat while both are NULL.
    __table_args__ = (Index("ix_user_oidc_identity", "oidc_issuer", "oidc_subject", unique=True),)


class SignInSession(SQLModel, table=True):
    """A Sign-in session (ADR-0004): a browser signed in through the identity provider.
    The cookie holds a random value; only its SHA-256 is stored, like ``Token``. Ending
    the session is deleting the row."""

    __tablename__ = "sign_in_session"

    id: str = Field(primary_key=True)
    token_hash: str = Field(index=True)
    user_id: str = Field(index=True)
    created_at: datetime = Field(default_factory=utcnow)
    # Hard expiry: created_at + oidc_session_max_age_s as it was at sign-in.
    expires_at: datetime
    # Soft expiry: when the provider's access token runs out. Past it only
    # /api/auth/status counts the session, and refreshes it. None: no refresh token, so
    # the session runs to its hard expiry.
    soft_expires_at: Optional[datetime] = None
    # The provider's latest ID token, sealed (app.sealed): the logout hint, and the
    # subject a refreshed one must repeat.
    id_token: str = ""
    # The sign-in's nonce, which a refreshed ID token that carries one must repeat. Kept
    # apart from id_token, which a refreshed token without a nonce replaces. "" on a
    # session from before this column: its id_token's nonce counts.
    nonce: str = ""
    # The provider's latest refresh token, sealed. Replaced by every refresh response.
    refresh_token: str = ""
    # settings.sign_in_digest at sign-in: a refresh under other values ends the session.
    settings: str = ""


class Server(SQLModel, table=True):
    """Desired state + identity. The thing the user defines and toggles."""

    __tablename__ = "server"

    id: str = Field(primary_key=True)
    slug: str = Field(index=True, unique=True)  # url-safe routing key in /s/<slug>/ (operator-renameable)
    name: str

    # launch spec
    runner: str = "npx"  # one of RUNNERS
    command: str = ""  # package name / image ref / argv0 / upstream URL (remote) / OpenAPI doc URL (openapi) / endpoint (graphql)
    # JSON array; always set by service. For runner="remote" this is [transport],
    # e.g. ["streamable-http"] or ["sse"]; for runner="openapi" it is [] or [base_url];
    # for runner="graphql" it is [] (introspect) or [schema_url].
    args: list = Field(sa_column=Column(JSON))
    # JSON object; always set by service. For remote/openapi/graphql this is the
    # upstream HTTP headers (e.g. {"Authorization": "Bearer …"}), not process env.
    # A secret value (app.sealed) is stored here encrypted and the API returns it as
    # "<hidden>". Being in ``env`` itself, the sealed values are covered by config_hash.
    env: dict = Field(sa_column=Column(JSON))
    # A detached Server carries its own binding declarations. NULL denotes older
    # or manually created Servers. Values live only in the Server's sealed env.
    required_env: list[str] | None = Field(default=None, sa_column=Column(JSON))
    # runner="openapi": the OpenAPI document itself, pasted or uploaded, for an API
    # whose spec isn't published at a URL. Set = ``command`` is blank and the bridge reads
    # this instead of fetching (it reaches the bridge on stdin, not in the size-capped
    # spec env var). Blank = fetch ``command``. Part of config_hash (as a digest).
    # Every other runner: always blank.
    openapi_document: str = ""
    # runner="graphql" only: the API's schema (SDL or an introspection result), pasted or
    # uploaded, for an API with introspection off; ``command`` stays the endpoint. Blank =
    # introspect the endpoint, or fetch the schema URL in ``args``. Reaches the bridge on
    # stdin like an OpenAPI document; part of config_hash (as a digest).
    graphql_schema: str = ""
    # JSON array; runner="docker" only — extra `docker run` options placed before the
    # image (e.g. --name, --shm-size=1g), validated at the service boundary
    # (runners.docker.run_args_error) and forced [] for every other runner. Nullable:
    # rows predating the column hold NULL, read as [].
    run_args: Optional[list] = Field(default=None, sa_column=Column(JSON))
    cwd: Optional[str] = None
    setup_script: str = ""
    # Local runners only: launch from a git checkout mcpelevator manages itself
    # (app.runners.repo) — cloned into <data_dir>/repos/<id>, brought to `repo_ref` (blank =
    # the default branch) on each activation, `post_clone_script` run there when the commit
    # or the script changed, and the command launched with the checkout as its cwd. For
    # servers distributed only as source ("clone, build, run"). Blank url = no checkout.
    # Part of config_hash, so a change restarts (and, when needed, rebuilds) the server.
    repo_url: str = ""
    repo_ref: str = ""
    post_clone_script: str = ""

    # JSON array of upstream tool names to hide from every exposed surface (MCP
    # tools/list + call, the REST/OpenAPI routes, and the group hub, which all funnel
    # through the bridge). Empty/NULL = expose every discovered tool (the default).
    # A hidden tool is dropped from listings AND refused on call, so a client holding a
    # stale list can't still invoke it. Part of the launch spec (config_hash), so a
    # change restarts the bridge — the reconciler re-applies the filter deterministically.
    # Nullable: rows predating the column hold NULL, read as [].
    disabled_tools: Optional[list] = Field(default=None, sa_column=Column(JSON))

    # JSON object of UPSTREAM tool name -> {"name": …, "description": …} (either optional):
    # the operator's relabelling of a tool whose own name/description a model handles badly
    # and which they can't fix upstream (a closed-source endpoint). Applied by the same
    # bridge transform as `disabled_tools`, so it reaches every surface, and keyed by the
    # upstream name so re-renaming or clearing a rename never orphans the entry. A renamed
    # tool answers to its NEW name only. Part of the launch spec (config_hash), so a change
    # restarts the bridge. Nullable: rows predating the column hold NULL, read as {}.
    tool_overrides: Optional[dict] = Field(default=None, sa_column=Column(JSON))

    # Reviewed, compiled tool.policy@1 contributions required by this Server.
    tool_policies: Optional[list] = Field(default=None, sa_column=Column(JSON))

    # Rewrite a `$schema` declaring exactly draft-07 (the dialect the MCP TypeScript SDK
    # hardcodes with no config option) on a proxied tool's inputSchema/outputSchema to
    # 2020-12 before advertising it, UNLESS the schema uses a construct whose meaning
    # changed between the two dialects (left as-is then — see
    # app.bridge.host._has_incompatible_draft07_construct) — and never touches any OTHER
    # dialect (draft-04, draft-06, a custom URI): this only catalogues draft-07's specific
    # incompatibilities, so normalizing a dialect it hasn't would be a guess, not a fix. A
    # strict client whose validator only accepts 2020-12 otherwise refuses EVERY tool such
    # a server declares (issue #123), even though the schema itself usually carries no
    # dialect-specific keywords. Applied by the same bridge transform as
    # `disabled_tools`/`tool_overrides`, so it reaches every surface. Opt-in (default off)
    # since it rewrites what the upstream literally declared. Part of the launch spec
    # (config_hash), so a change restarts the bridge.
    normalize_schema_dialect: bool = False

    # Stdio runners only (ignored by the bridge for `remote`): let the shared stdio child's
    # server-initiated requests (roots/list, sampling, elicitation) reach the client whose
    # request it is serving. The bridge keeps ONE child per server for every client, and a
    # request from the child names no caller, so by default those requests are refused
    # (roots answer [], sampling/elicitation are declined) rather than risk reaching the
    # wrong client (issue #143). On, the bridge runs one proxied request at a time per child
    # so the child can only be asking the current caller — correct routing for a throughput
    # cost on this server only. Part of the launch spec (config_hash), so a change restarts
    # the bridge.
    serialize_client_requests: bool = False

    # Stdio runners with ``serialize_client_requests`` only (the service rejects it
    # otherwise): when a tool call fails, append the child's stderr from that call's
    # window (scrubbed, last lines, capped) to the error result (issue #227). Serializing
    # is what makes the window attributable: one request holds the child at a time. Part
    # of the launch spec (config_hash, only when on), so a change restarts the bridge.
    attach_stderr_on_error: bool = False

    # uvx runner only: launch with the Python mcp SDK held below 2.0
    # (``uvx --with "mcp<2" <package>``) — a compatibility escape hatch for servers
    # that haven't caught up with the SDK's 2.x line. The runner injects the pin at
    # spec-build time, so the stored ``args`` stay exactly what the operator wrote
    # (and the friendly editor fields keep round-tripping). Part of config_hash (it
    # changes the launch argv), so toggling restarts the bridge. Forced False for
    # every other runner at the service boundary.
    pin_mcp1: bool = False

    # exposure (folded 1:1)
    mcp_http: bool = True
    rest_openapi: bool = False
    auth_provider: str = "inherit"  # inherit | none | bearer

    # upstream OAuth (runner="remote" only). When set, mcpelevator authenticates to
    # the upstream via an OAuth 2.1 authorization-code grant instead of the static
    # `env` headers. The obtained tokens/DCR client info live in a file store
    # (app.auth.oauth_store), NOT here — so authenticating never re-hashes the row or
    # bounces the bridge. `oauth_client_id`/`oauth_client_secret` are optional static
    # client credentials; empty means Dynamic Client Registration.
    oauth: bool = False
    oauth_scopes: str = ""  # space-separated scopes to request (empty = server default)
    oauth_client_id: Optional[str] = None
    oauth_client_secret: Optional[str] = None
    # How the sign-in identifies this instance to the provider when no static client
    # id is set: 'inherit' defers to the `upstream_oauth_client_mode` runtime setting;
    # 'auto'/'cimd'/'dcr' pin it for this server (see auth.oauth_flow). Control-plane
    # sign-in concern only — outside config_hash, changing it never bounces the bridge,
    # and (unlike a client id/upstream change) it never invalidates stored tokens.
    # Rows migrated by ADD COLUMN default to '' — read as 'inherit'.
    oauth_client_mode: str = "inherit"  # inherit | auto | cimd | dcr

    # Idle quiescence: seconds of no proxy traffic before the supervisor stops the
    # bridge (state "idle") and the proxy restarts it on the next request. NULL =
    # inherit the `idle_timeout_s` runtime setting; 0 = never idle this server.
    # Excluded from config_hash — changing it must not bounce a running bridge.
    idle_timeout_s: Optional[int] = None

    # Startup deadlines, in seconds: ``start_timeout_s`` bounds the setup script and the
    # readiness wait (each, per attempt), ``repo_build_timeout_s`` the checkout + post-clone
    # build. NULL = inherit MCPE_START_TIMEOUT_S / MCPE_REPO_BUILD_TIMEOUT_S. Supervisor
    # concerns, not launch config: outside config_hash, read when an activation starts.
    start_timeout_s: Optional[int] = None
    repo_build_timeout_s: Optional[int] = None

    # Optional health check, one form per server (issue #225): a TOOL call through the
    # bridge's own /mcp (``health_check_tool`` = the exposed name, with
    # ``health_check_arguments``; fails on an exception or isError), or — local runners
    # only — a shell COMMAND run like the setup script, with the child's env and cwd (fails
    # on a non-zero exit). It runs at readiness, inside the startup deadline, and every
    # ``health_check_interval_s`` seconds against a running unit (NULL = readiness only),
    # where a failure marks the unit unhealthy until a later check passes. Supervisor
    # concerns, like the startup deadlines: outside config_hash, so an edit never bounces
    # a healthy bridge. NULL/blank = no check.
    health_check_tool: Optional[str] = None
    health_check_arguments: Optional[dict] = Field(default=None, sa_column=Column(JSON))
    health_check_command: Optional[str] = None
    health_check_interval_s: Optional[int] = None

    # desired runtime
    enabled: bool = False
    config_hash: str = ""  # idempotency anchor
    source: str = "manual"  # manual | import | catalog:<id>

    # Ownership: the User who created (or was assigned) this server. NULL means
    # admin-owned — the deterministic upgrade default (pre-multi-user rows migrate
    # to NULL), visible to admins only. Excluded from config_hash — reassigning an
    # owner must not bounce a running bridge. Indexed: every member request
    # filters on it (visibility), as does count_servers_owned.
    owner_id: Optional[str] = Field(default=None, index=True)
    account_profile_env: Optional[str] = None  # Set by approved account setup, retained across edits.
    owner_generation: int = 0  # Advances on transfer, including transfer back.

    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class RecentOutcome(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    server_id: str = Field(index=True)
    observed: float = Field(index=True)
    tool: str
    category: str
    elapsed_ms: int | None
    correlation_id: str | None


class ServerRuntime(SQLModel, table=True):
    """Observed state, reconciler-owned. Persisted only so the UI shows truth
    across control-plane restarts; never authoritative."""

    __tablename__ = "server_runtime"

    server_id: str = Field(primary_key=True, foreign_key="server.id")
    state: str = "stopped"  # one of STATES
    pid: Optional[int] = None
    port: Optional[int] = None
    last_error: Optional[str] = None
    restart_count: int = 0
    last_health: Optional[datetime] = None
    # cached [{name, description, has_output_schema}] for the UI (see unit.tool_summary)
    tools: list = Field(sa_column=Column(JSON))
    # config_hash of the unit ``tools`` was probed from ("" when empty), so a reader
    # can tell a list that still describes the old launch spec after an edit (#206).
    tools_config_hash: str = ""
    updated_at: datetime = Field(default_factory=utcnow)


# The ``UsageBucket.tool`` value standing for data-plane traffic that isn't a tool
# call at all. Defined beside the column so both the recording rules
# (app.usage.attribution) and the aggregate queries (app.db.repo) read the sentinel
# from one place instead of each spelling the empty string themselves.
NOT_A_TOOL = ""

# Where calls to tool names past the per-bucket cardinality cap are pooled. NOT the
# `NOT_A_TOOL` sentinel: these ARE tool calls, and folding them into plain traffic
# would move real calls out of `tool_calls` and into `other_requests`.
#
# Not a legal MCP tool name (which is an identifier), so no server can ADVERTISE
# it and it can never displace a discovered tool. A CLIENT can still send it —
# the counter is keyed on the name the caller asked for, and callers may ask for
# anything — in which case its calls merge into this row. That is the correct
# outcome, not a collision to defend against: a call to a name the server does not
# expose is unrecognised traffic, which is exactly what this row counts. Treating
# it specially would make one nonexistent name behave unlike every other.
OVERFLOW_TOOL = "(other tools)"


class UsageBucket(SQLModel, table=True):
    """Data-plane usage counters, pre-aggregated per (server, tool, UTC hour).

    Answers "has anything ever actually called this tool?" — the question a
    per-tool rename/description edit is made against. Counts only, never
    arguments or results: a usage row must not become a shadow copy of the
    traffic it summarizes.

    ``tool`` is the EXPOSED tool name (what the client asked for, so it lines up
    with what ``tools/list`` advertises and what the operator edits), or ``""``
    for data-plane traffic that isn't a tool call at all — ``initialize``,
    ``tools/list``, the SSE GET. Keeping both in one table means a server with
    connections but no tool calls is distinguishable from one nothing ever
    reached, which is exactly the "should I rename it?" signal.

    Hourly buckets: fine enough to graph a day, coarse enough that a busy server
    writes a bounded number of rows. Rows are pruned past the
    ``usage_retention_days`` setting, and dropped with their server.
    """

    __tablename__ = "usage_bucket"

    server_id: str = Field(primary_key=True, foreign_key="server.id")
    tool: str = Field(primary_key=True)
    # Indexed on its own as well as being the LAST primary-key column: retention
    # prunes with `DELETE ... WHERE bucket < cutoff`, a global predicate SQLite
    # cannot seek through a trailing key column, so without this every hourly
    # prune full-scans the table inside a write transaction.
    bucket: datetime = Field(primary_key=True, index=True)
    calls: int = 0
    last_call_at: datetime = Field(default_factory=utcnow)


class Setting(SQLModel, table=True):
    """Runtime-mutable key/value settings (JSON-encoded values)."""

    __tablename__ = "setting"

    key: str = Field(primary_key=True)
    value: str  # JSON-encoded


class Token(SQLModel, table=True):
    """A bearer token. Only the SHA-256 hash is stored; the plaintext is shown
    to the user exactly once at creation. Revoking = hard delete (v1)."""

    __tablename__ = "token"

    id: str = Field(primary_key=True)
    name: str
    token_hash: str = Field(index=True)
    prefix: str  # first chars of the plaintext, for UI identification only
    # "all" authorizes every bearer-protected server; a server.id restricts the
    # token to that one server (enforced in app/auth/bearer.py).
    scope: str = "all"
    # The User this token belongs to. For scope="control" this IS the login
    # credential's identity: NULL resolves to admin (legacy tokens minted before
    # multi-user, and boot/recovery mints, keep full power). For data-plane scopes
    # it records who minted the token, so members manage only their own. Indexed:
    # token visibility and per-user revocation sweeps filter on it.
    user_id: Optional[str] = Field(default=None, index=True)
    created_at: datetime = Field(default_factory=utcnow)
