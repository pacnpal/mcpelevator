"""Runner seam — turns a Server row into a literal process spec.

A Runner is a pure function ``Server -> ProcessSpec`` (no I/O, no globals): same
row always yields the same argv (Determinism). ``build_spec`` alone reads the env key
file, to decrypt a locked server's env (app.sealed). The bridge host then launches that
argv as a stdio MCP server via FastMCP's ``StdioTransport``. Adding a new runner
type is one small module that registers a builder — callers never change.

We store ``command``/``args`` verbatim in the mcpServers-compatible shape, so the
default builder is near-passthrough; per-runner modules add only what differs
(e.g. docker injects hardening flags).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any

from app import sealed
from app.db.models import Server


@dataclass(frozen=True)
class ProcessSpec:
    """What the bridge host will front.

    For ``transport == "stdio"`` (the default, every local runner) this is the
    literal stdio command to launch: ``command``/``args``/``env``/``cwd``. For a
    remote runner the same fields are reused with different meaning — ``command``
    is the upstream URL, ``env`` is the upstream HTTP headers, and ``transport``
    selects the remote client (``streamable-http`` | ``sse``). The discriminator
    keeps the runner seam a pure ``Server -> ProcessSpec`` mapping either way.
    """

    command: str
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)  # server-specific vars / headers
    cwd: str | None = None
    setup_script: str = ""
    # A git checkout to launch from (app.runners.repo): {"url", "ref", "post_clone_script"},
    # or None. The supervisor prepares it before setup and resolves ``cwd`` inside it — the
    # builder stays pure, so it never sees where the data dir is.
    repo: dict | None = None
    # Per-tool policy, applied together by one FastMCP transform in the bridge (see
    # app.bridge.host._tool_transform). `disabled_tools` are upstream names dropped from
    # tools/list and refused on call; `tool_overrides` maps an upstream name to a
    # replacement name, description and/or aliases. Empty = serve every tool as declared.
    disabled_tools: list[str] = field(default_factory=list)
    tool_overrides: dict[str, dict[str, Any]] = field(default_factory=dict)
    # Rewrite a legacy `$schema` dialect (draft-07, …) on every proxied tool's
    # inputSchema/outputSchema to 2020-12 before advertising it — see
    # app.bridge.host._tool_transform and Server.normalize_schema_dialect.
    normalize_schema_dialect: bool = False
    # Route a stdio child's server-initiated requests to the calling client by serving one
    # request at a time — see app.bridge.host._StdioRouting and
    # Server.serialize_client_requests. The bridge ignores it for a remote transport.
    serialize_client_requests: bool = False
    # Append the stdio child's stderr from a failed call's window to its error result —
    # see app.bridge.host._StderrTee and Server.attach_stderr_on_error. Only meaningful
    # with ``serialize_client_requests``; the bridge ignores it otherwise.
    attach_stderr_on_error: bool = False
    # The ``env`` keys whose values were sealed at rest (app.sealed), filled by
    # :func:`build_spec` where it decrypts them. The bridge only needs them for
    # ``attach_stderr_on_error``: a child can echo a bare secret value that debug.scrub
    # doesn't recognize, and that block goes to callers, not just the operator.
    secret_env_keys: list[str] = field(default_factory=list)
    transport: str = "stdio"  # stdio | streamable-http | sse
    # For a remote runner that authenticates via OAuth: the config the bridge needs to
    # build an OAuth httpx auth on the upstream transport (server id -> token file,
    # url, scopes, static client creds). None for every other server. The tokens
    # themselves are NOT here — the bridge reads/refreshes them from the shared file
    # store keyed by server id (see app.auth.oauth_store).
    oauth: dict | None = None
    # When True the bridge host does NOT merge the control plane's full os.environ into
    # the child; it passes only a minimal allowlist (PATH/HOME/DOCKER_*) plus ``env``.
    # The docker runner sets this so a container's ``-e KEY`` passthrough can only ever
    # reach the operator-declared vars, never the elevator's own secrets (admin token,
    # DB creds). Harmless for other stdio runners, so it stays a plain opt-in flag.
    minimal_env: bool = False
    # Forward the caller's Authorization (and other request headers) to a remote
    # upstream. Off for every real upstream, since it would disclose the caller's credential,
    # and on only for the built-in server, whose upstream is this control plane itself.
    forward_authorization: bool = False
    # MCP server instructions for the bridge to answer initialize with (the built-in
    # server's; a real upstream's never reach a proxy). Empty = none.
    instructions: str = ""
    publication_revision: str | None = None
    # A stored API document for the bridge: the openapi runner's OpenAPI document (served
    # instead of fetching ``command``) or the graphql runner's schema (instead of
    # introspecting). Too big for the spec env var, so the supervisor writes it to the
    # bridge's stdin.
    document: str = ""


Builder = Callable[[Server], ProcessSpec]
_BUILDERS: dict[str, Builder] = {}


def register(runner: str) -> Callable[[Builder], Builder]:
    def deco(fn: Builder) -> Builder:
        _BUILDERS[runner] = fn
        return fn
    return deco


def build_spec(server: Server) -> ProcessSpec:
    builder = _BUILDERS.get(server.runner)
    if builder is None:
        raise ValueError(f"no runner builder registered for {server.runner!r}")
    spec = builder(server)
    # A locked server's env is sealed at rest (app.sealed). Decrypting here, once, keeps
    # every builder unaware of it; no builder puts an env value in argv, so the env dict
    # is the only place one lands.
    secret_keys = sorted(key for key, value in spec.env.items() if sealed.is_sealed(value))
    if secret_keys:
        spec = replace(spec, env=sealed.unseal_env(spec.env), secret_env_keys=secret_keys)
    return spec


def passthrough(server: Server) -> ProcessSpec:
    """Verbatim command/args — the shared default for npx/uvx/command."""
    return ProcessSpec(
        command=server.command,
        args=list(server.args or []),
        env=dict(server.env or {}),
        cwd=server.cwd,
        setup_script=server.setup_script or "",
        repo=(
            {
                "url": server.repo_url,
                "ref": server.repo_ref or "",
                "post_clone_script": server.post_clone_script or "",
            }
            if server.repo_url
            else None
        ),
        disabled_tools=list(server.disabled_tools or []),
        tool_overrides={k: dict(v) for k, v in (server.tool_overrides or {}).items()},
        normalize_schema_dialect=bool(server.normalize_schema_dialect),
        serialize_client_requests=bool(server.serialize_client_requests),
        attach_stderr_on_error=bool(server.attach_stderr_on_error),
    )
