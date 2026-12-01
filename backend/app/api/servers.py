"""Server control-plane CRUD + lifecycle.

Handlers only read freely and WRITE DESIRED STATE — they never spawn/kill. They
``nudge()`` the supervisor, which reconciles asynchronously. Live state for the
response is read from the supervisor unit (current), falling back to the persisted
runtime row, then ``stopped``.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable
from contextlib import nullcontext
from datetime import timezone
from functools import cache

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from sqlalchemy import func
from sqlmodel import Session, select
from starlette.responses import Response, StreamingResponse

from app.account_setup.lifecycle import transferring
from app.account_setup.runtime import profile_for, profile_key
from app.account_setup.transfer import transfer_account
from app.api import library
from app.api.server_access import bridge_caller_headers
from app.api.server_access import visible_server as _visible
from app.api.server_access import visible_enabled_now as _visible_enabled_now
from app.api.server_access import visible_now as _visible_now
from app.api.schemas import (
    CacheCleared,
    ImportResult,
    ImportSkipped,
    ImportWarning,
    OAuthStatus,
    GraphqlPreview,
    GraphqlPreviewRequest,
    OpenapiPreview,
    OpenapiPreviewRequest,
    ListedServer,
    ServerClone,
    ServerCreate,
    ServerDetail,
    ServerSummary,
    ServerUpdate,
    ServerUsage,
    StartupFloor,
    StartupStatus,
    ToolCallRequest,
    ToolCallResult,
    Transports,
    Urls,
)
from app import mcpb, sealed, usage
from app.api.tool_artifacts import project_tool_content
from app.api.util import copy_base_url, oauth_public_base, resync_groups
from app.auth import oauth_flow, policy
from app.auth.control_plane import enforcement_enabled
from app.auth.middleware import provider_name, request_allowlist
from app.auth import principal as principal_mod
from app.auth.principal import Principal, current_principal
from app.auth.oauth_store import ServerTokenStorage
from app.config import get_settings
from app.db import FIRST_CLIENT_PENDING, get_engine, get_session, repo
from app.db.models import BUILTIN_RUNNER, Server, Token, User
from app.runners import cache as server_cache
from app.runners import repo as repo_checkout
from app.groups import registry as group_registry
from app.outcomes.calls import observe
from app.plugins.comparison_jobs import comparison_key
from app.plugins.serving_policy import visible_tools
from app.plugins import detached, publication
from app.util import host_only
from app.supervisor.unit import HealthCheck
from app.registry import portable, service
from app.registry import settings as runtime_settings

router = APIRouter()
router.include_router(library.router)


def _startup_floors(checkout: bool, setup: bool, health: bool) -> list[StartupFloor]:
    floors: list[StartupFloor] = []
    if checkout:
        floors.append("checkout")
    if setup:
        floors.append("setup")
    floors.extend(("bridge", "readiness"))
    if health:
        floors.append("health")
    floors.append("ready")
    return floors


def _queued_status(server: Server, started_at=None, message=None) -> StartupStatus:
    started_at = started_at or server.updated_at
    if started_at.tzinfo is None:
        started_at = started_at.replace(tzinfo=timezone.utc)
    local = server.runner in service.LOCAL_EXEC_RUNNERS
    return StartupStatus(
        phase="queued",
        floors=_startup_floors(
            local and bool(server.repo_url), local and bool(server.setup_script),
            HealthCheck.from_server(server) is not None,
        ),
        attempt=1,
        max_attempts=get_settings().restart_budget,
        activation_started_at=started_at,
        message=message,
    )


def _live_state(server: Server, sup, session: Session):
    state, error, pid, port, tools, status = _observed_state(server, sup, session)
    return state, error, pid, port, visible_tools(session, server, tools or []), status


def _observed_state(server: Server, sup, session: Session):
    unit = sup.unit(server.id)
    requested_at = sup.activation_requested_at(server.id)
    runtime = repo.get_runtime(session, server.id)
    if server.enabled:
        # A unit whose teardown FAILED is still a restart in progress — the supervisor
        # retries the stop on a backoff — but one with a reason. It reaches the same
        # "starting" shape as any queued restart below, so carry the reason with it
        # rather than leaving the operator on a spinner that never explains itself.
        # It goes in the STATUS message, not just last_error: while a startup is active
        # both the card and the detail page hide last_error and render the status
        # message, so that is the only line an operator would actually see.
        stop_error = sup.teardown_error(server.id)
        if requested_at is not None:
            return (
                "starting", stop_error, None, None, [],
                _queued_status(server, requested_at, stop_error),
            )
        if unit is not None and (
            unit.config_hash != server.config_hash or unit.state in ("stopped", "stopping")
        ):
            return (
                "starting", stop_error, None, None, [],
                _queued_status(server, message=stop_error),
            )
        if unit is None:
            # "idle" is a deliberate quiescence, not a startup in progress: surface it
            # as-is (with the cached tool list) instead of the queued/starting shape.
            if runtime is not None and runtime.state in ("failed", "unhealthy", "idle"):
                return runtime.state, runtime.last_error, None, None, runtime.tools, None
            started_at = runtime.updated_at if runtime is not None else server.updated_at
            return "starting", None, None, None, [], _queued_status(server, started_at)
    else:
        if unit is not None and unit.state != "stopped":
            return "stopping", None, None, None, [], None
        if runtime is not None and runtime.state != "stopped":
            return "stopping", None, None, None, [], None
    if unit is not None:
        status = None
        if unit.startup_status is not None:
            status = StartupStatus(
                **vars(unit.startup_status),
                floors=_startup_floors(
                    bool(unit.spec.repo), bool(unit.spec.setup_script),
                    unit.health_check is not None or unit.startup_status.phase == "health",
                ),
            )
        return unit.state, unit.last_error, unit.pid, unit.port, unit.tools, status
    if runtime is not None:
        return runtime.state, runtime.last_error, runtime.pid, runtime.port, runtime.tools, None
    return "stopped", None, None, None, [], None




def _owner_name(session: Session, owner_id: str | None) -> str | None:
    if owner_id is None:
        return None
    user = repo.get_user(session, owner_id)
    return user.name if user is not None else None


_LAUNCH_FIELDS = {
    "runner", "command", "args", "run_args", "env", "cwd", "setup_script", "pin_mcp1",
    "repo_url", "repo_ref", "post_clone_script", "openapi_document", "graphql_schema",
    # Not launch config (outside config_hash), but it executes on the host like the
    # setup script, so shaping it takes the same local-runner permission.
    "health_check_command",
}


def _row_launch_value(row: Server, key: str):
    """A row's launch field normalized to the shape the form sends, so a legacy
    NULL never reads as a 'change' against the form's [] / false."""
    if key == "run_args":
        return getattr(row, key) or []
    if key == "pin_mcp1":
        return bool(getattr(row, key))
    if key == "env":  # as the form got it: a kept hidden value comes back "<hidden>"
        return sealed.masked(row.env or {})
    if key in ("repo_url", "repo_ref", "post_clone_script", "openapi_document", "graphql_schema"):
        return getattr(row, key) or ""
    if key == "health_check_command":
        return (getattr(row, key) or "").strip() or None
    return getattr(row, key)


def _launch_touched(row: Server, changes: dict) -> bool:
    """Would ``changes`` alter WHAT this server executes? Compares VALUES, not key
    presence: the SPA's edit form resends the whole config, so a name-only save
    carries unchanged launch fields and must not count. run_args and pin_mcp1 are
    nullable in storage (legacy rows hold NULL, read as [] / false) while the form
    always sends a value — normalized so NULL vs the empty value isn't a "change"."""
    return any(
        _sent_launch_value(changes, k) != _row_launch_value(row, k)
        for k in changes.keys() & _LAUNCH_FIELDS
    )


def _sent_launch_value(changes: dict, key: str):
    # A blank health check command and none at all are the same thing (no check).
    if key == "health_check_command":
        return (changes[key] or "").strip() or None
    return changes[key]


def _fresh(session: Session, principal: Principal) -> Principal:
    """The principal's check-time view for authorization INSIDE a serialized write
    (see principal.refresh). Fails closed with the standard 401 when the caller's
    user row was deleted while the request was in flight."""
    fresh = principal_mod.refresh(session, principal)
    if fresh is None:
        raise HTTPException(
            status_code=401,
            detail="control-plane auth required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return fresh


def _require_start_access(
    session: Session, server: Server, principal: Principal, load_approved: Callable[[], dict] | None = None
) -> None:
    publication.require_dependencies(session, server, load_approved)
    if server.required_env is not None:
        policy.require_runner_allowed(principal, service.effective_runner(server.runner, server.command))


def _set_enabled_visible(
    session: Session, server_id: str, principal: Principal, enabled: bool
) -> Server:
    """Toggle desired state with visibility RE-CHECKED under the config write lock:
    the handler's entry check precedes the lock wait, and an owner reassignment
    committing in that gap — under this same lock — must make the former owner's
    toggle 404, not flip the new owner's server. Runs in a worker thread (the lock
    is reentrant, so set_enabled's own acquisition is a no-op)."""
    with service.config_write_lock():
        session.expire_all()  # re-reads must see state committed while we waited
        fresh = _fresh(session, principal)
        server = policy.require_visible_server(fresh, repo.get_server(session, server_id))
        if enabled:
            _require_start_access(session, server, fresh)
        return service.set_enabled(session, server_id, enabled)


def _requires_owner_token(server: Server) -> bool:
    try:
        return bool(profile_key(server))
    except OSError:
        # An unreadable legacy profile binding cannot establish anonymous access.
        return True


def _accepts_unauthenticated_requests(server: Server, provider: str, *, control_enforced: bool) -> bool:
    # Transport advertisement flags do not establish protection.
    return (
        server.enabled
        and provider == "none"
        and not (server.runner == BUILTIN_RUNNER and control_enforced)
        and not _requires_owner_token(server)
    )


def _summary(server: Server, sup, session: Session, base: str, live=None) -> ServerSummary:
    state, last_error, pid, port, tools, startup_status = live or _live_state(
        server, sup, session
    )
    auth = server.auth_provider
    if auth == "inherit":
        auth = runtime_settings.default_auth_provider(session)
    no_auth_when_exposed = _accepts_unauthenticated_requests(server, auth, control_enforced=True)
    current_no_auth = _accepts_unauthenticated_requests(
        server, auth, control_enforced=server.runner == BUILTIN_RUNNER and enforcement_enabled(session)
    )
    # Legacy DBs (the old schema accepted any string) may hold e.g. "Bearer"; coerce
    # to the response model's Literal so a single bad row can't 500 the whole dashboard.
    auth = (auth or "").strip().lower()
    if auth not in ("none", "bearer", "oauth"):
        auth = "none"
    return ServerSummary(
        id=server.id,
        slug=server.slug,
        name=server.name,
        runner=server.runner,
        enabled=server.enabled,
        state=state,
        transports=Transports(mcp_http=server.mcp_http, rest_openapi=server.rest_openapi),
        urls=Urls(
            mcp=f"{base}/s/{server.slug}/mcp" if server.mcp_http else None,
            rest=f"{base}/s/{server.slug}/rest" if server.rest_openapi else None,
        ),
        auth=auth,
        no_auth_when_exposed=no_auth_when_exposed,
        accepts_unauthenticated_requests=current_no_auth,
        requires_owner_token=_requires_owner_token(server),
        last_error=last_error,
        pid=pid,
        port=port,
        tools_count=len(tools or []),
        tool_names=[t["name"] for t in tools or []],
        startup_status=startup_status,
        owner_id=server.owner_id,
        owner_name=_owner_name(session, server.owner_id),
    )


def _oauth_signature(server: Server) -> tuple:
    """The OAuth-affecting config of a server. When this changes across a PATCH, the
    stored tokens (for the old upstream/provider/client) must be discarded."""
    return (
        bool(server.oauth),
        server.command,  # upstream URL — tokens are bound to this resource
        server.oauth_scopes or "",
        server.oauth_client_id,
        server.oauth_client_secret,
    )


def _oauth_status(server: Server) -> OAuthStatus:
    """OAuth auth state for a remote server (reads the shared token file)."""
    if not server.oauth:
        return OAuthStatus()
    st = ServerTokenStorage(server.id).status()
    return OAuthStatus(
        enabled=True,
        authenticated=st["authenticated"],
        needs_auth=not st["authenticated"],
        expires_at=st["expires_at"],
        has_refresh_token=st["has_refresh_token"],
    )


def _comparison_scope(server: Server, tool: dict, principal: Principal) -> str | None:
    if server.runner != "publication" or not tool.get("published_comparison"):
        return None
    return comparison_key(
        "playground", server.id, server.owner_generation, server.config_hash, tool["name"],
        principal.user_id or principal.name, principal.token_id,
        "dashboard-session" if principal.session_id else None,
        principal.identity,
    )


def _detail(
    server: Server, sup, session: Session, base: str, *, include_document: bool = False
) -> ServerDetail:
    live = _live_state(server, sup, session)
    summary = _summary(server, sup, session, base, live)
    tools = live[4]
    execution = None
    if server.required_env is not None:
        execution = "detached"
    elif server.runner == "publication":
        execution = "plugin-backed"
    return ServerDetail(
        **summary.model_dump(),
        public_url_check=repo.setting_get(session, "public_url_check"),
        execution=execution,
        missing_bindings=service.missing_bindings(server),
        command=server.command,
        args=server.args,
        run_args=server.run_args or [],
        env=sealed.masked(server.env or {}),
        secret_env=sealed.secret_keys(server.env or {}),
        cwd=server.cwd,
        setup_script=server.setup_script or "",
        repo_url=server.repo_url or "",
        repo_ref=server.repo_ref or "",
        post_clone_script=server.post_clone_script or "",
        # Opt-in: the detail page polls this route, and a stored document can run to
        # megabytes. Only the edit form asks for it.
        openapi_document=(server.openapi_document or "") if include_document else "",
        graphql_schema=(server.graphql_schema or "") if include_document else "",
        document_stored=bool(server.openapi_document or server.graphql_schema),
        pin_mcp1=bool(server.pin_mcp1),
        auth_provider=server.auth_provider,
        oauth=bool(server.oauth),
        oauth_scopes=server.oauth_scopes or "",
        oauth_client_id=server.oauth_client_id,
        oauth_has_client_secret=bool(server.oauth_client_secret),
        # '' on rows migrated by ADD COLUMN reads as inherit — canonicalize here.
        oauth_client_mode=server.oauth_client_mode or "inherit",
        oauth_status=_oauth_status(server),
        idle_timeout_s=server.idle_timeout_s,
        start_timeout_s=server.start_timeout_s,
        repo_build_timeout_s=server.repo_build_timeout_s,
        health_check_tool=server.health_check_tool,
        health_check_arguments=server.health_check_arguments,
        health_check_command=server.health_check_command,
        health_check_interval_s=server.health_check_interval_s,
        disabled_tools=list(server.disabled_tools or []),
        tool_overrides={k: dict(v) for k, v in (server.tool_overrides or {}).items()},
        normalize_schema_dialect=bool(server.normalize_schema_dialect),
        serialize_client_requests=bool(server.serialize_client_requests),
        attach_stderr_on_error=bool(server.attach_stderr_on_error),
        config_hash=server.config_hash,
        source=server.source,
        mcpb_exportable=mcpb.exportable(server),
        tools=tools or [],
    )


@router.get("/shell/summary")
async def shell_summary(
    request: Request,
    response: Response,
    overview: bool = False,
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
):
    """Direct endpoint posture and navigation counts scoped to the current principal."""
    response.headers["Cache-Control"] = "private, no-store"
    managed_hosts = request.app.state.controllers.hosts
    off_host_allowed = runtime_settings.allow_private_lan(session) or any(
        host not in managed_hosts
        for entry in request_allowlist(session)
        if (host := host_only(entry).rstrip("."))
    )
    default = runtime_settings.default_auth_provider(session)
    enforced = enforcement_enabled(session)
    setup = None
    if principal.is_admin and repo.setting_get(session, FIRST_CLIENT_PENDING, False):
        setup = {"server_id": None, "started": False}
    setup_rank = None
    attention = no_auth = 0
    for server in policy.visible_servers(principal, repo.list_servers(session)):
        state, _, _, _, _, startup = _observed_state(server, request.app.state.supervisor, session)
        if setup is not None and server.runner != BUILTIN_RUNNER:
            started = state in ("running", "idle") and startup is None
            # Prefer a connectable transport, then a Server already serving it.
            rank = (server.mcp_http, started)
            if setup_rank is None or rank > setup_rank:
                setup_rank = rank
                setup = {"server_id": server.id, "started": started}
        if state in ("failed", "unhealthy") and startup is None:
            attention += 1
        if _accepts_unauthenticated_requests(server, provider_name(server, default), control_enforced=enforced):
            no_auth += 1
    summary = {"off_host_allowed": off_host_allowed, "attention": attention, "no_auth": no_auth}
    if principal.is_admin:
        if setup is not None:
            summary["first_client_setup"] = setup
        summary["group_count"] = len(group_registry.read(session))
        summary["user_count"] = session.exec(select(func.count()).select_from(User)).one()
    token_count = select(func.count()).select_from(Token)
    if not principal.is_admin:
        token_count = token_count.where(Token.user_id.is_not(None), Token.user_id == principal.user_id)
    summary["token_count"] = session.exec(token_count).one()
    if overview:
        summary["posture"] = {
            "default_server_auth": default,
            "control_plane_auth": runtime_settings.control_plane_auth(session),
            "control_enforced": enforced,
            "public_url": runtime_settings.public_base_url(session) or None,
            "sso_enabled": bool(repo.setting_get(session, "oidc_enabled", False)),
        }
    return summary


def _can_start(
    session: Session, server: Server, principal: Principal, load_approved: Callable[[], dict]
) -> bool:
    if server.enabled:
        return False
    try:
        _require_start_access(session, server, principal, load_approved)
        service.require_startable(session, server)
    except (OSError, ValueError, HTTPException):
        return False
    return True


@router.get("/servers", response_model=list[ListedServer])
async def list_servers(
    request: Request,
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
):
    sup = request.app.state.supervisor
    base = copy_base_url(request)
    servers = policy.visible_servers(principal, repo.list_servers(session))

    @cache
    def load_approved():
        return publication.approved_packages(session)

    return [
        ListedServer(
            **_summary(server, sup, session, base).model_dump(),
            can_start=_can_start(session, server, principal, load_approved),
        )
        for server in servers
    ]


@router.get("/servers/export", response_model=portable.ServerExport)
def export_servers(
    response: Response,
    ids: list[str] | None = Query(default=None),
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
):
    """Every server the caller can see (or just ``ids``) in mcpelevator's own export
    format. Secret values are left out and named under ``withheld_env``; re-import the
    document with ``POST /servers/import``."""
    servers = policy.visible_servers(principal, repo.list_servers(session))
    if ids:
        wanted = set(ids)
        servers = [s for s in servers if s.id in wanted]
        missing = wanted - {s.id for s in servers}
        if missing:
            raise HTTPException(404, "server not found")
    # Scoped to who asked (a member sees only their own servers).
    response.headers["Cache-Control"] = "no-store"
    return portable.export_servers(servers)


@router.get("/servers/{server_id}/definition", response_model=detached.Definition)
def export_detached_definition(
    server_id: str,
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
):
    server = _visible(principal, session, server_id)
    if server.required_env is None:
        raise HTTPException(404, "Detached definition unavailable")
    if server.tool_policies:
        raise HTTPException(409, "Definitions with instance-bound tool policies cannot be exported")
    try:
        return detached.definition(server)
    except ValueError:
        raise HTTPException(422, "The saved launch configuration cannot be exported") from None


@router.post("/servers/import-definition", response_model=ServerSummary, status_code=201)
def import_detached_definition(
    payload: detached.Definition,
    request: Request,
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
):
    with service.config_write_lock():
        session.rollback()
        server = detached.prepare(
            session, _fresh(session, principal), payload.launch, name=payload.name, source="definition"
        )
        repo.create_server(session, server)
    return _summary(server, request.app.state.supervisor, session, copy_base_url(request))


@router.post("/servers", response_model=ServerSummary, status_code=201)
async def create_server(
    payload: ServerCreate,
    request: Request,
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
):
    """
    Create a new server in the desired state.
    
    Parameters:
        payload (ServerCreate): Server configuration to persist.
        request (Request): Incoming request used to access the supervisor and base URL.
        session (Session): Database session.
    
    Returns:
        ServerSummary: The created server summary.
    """
    fields = payload.model_dump()
    # Provenance: only a "catalog:<id>" (a registry install) or "github:<owner>/<repo>" (an
    # install from a GitHub repository) value is trusted; any other client-supplied string falls
    # back to the service default ("manual"). Cap length so a giant value can't bloat the row.
    raw_source = fields.pop("source", None)
    if isinstance(raw_source, str) and raw_source.startswith(("catalog:", "github:")):
        fields["source"] = raw_source[:200]
    else:
        fields["source"] = "manual"
    # Multi-user: runner permission is checked BEFORE anything persists (fast, for
    # a clean error), and RE-CHECKED against the refreshed principal inside the
    # config write lock — a permission revocation commits under that same lock, so
    # a create that raced it must observe the revoked flag, not its entry-time
    # snapshot. The creator becomes the owner (synthetic admins -> admin-owned).
    policy.require_runner_allowed(principal, fields.get("runner") or "npx")
    fields["owner_id"] = principal.user_id

    def _create():
        with service.config_write_lock():
            session.expire_all()  # re-reads must see state committed while we waited
            policy.require_runner_allowed(
                _fresh(session, principal), fields.get("runner") or "npx"
            )
            return service.create_server(session, **fields)

    try:
        # Threadpool: the config write derives config_hash with scrypt (memory-hard by
        # design) — keep that off the event loop so /s proxy traffic isn't stalled.
        server = await run_in_threadpool(_create)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    sup = request.app.state.supervisor
    if server.enabled:
        sup.request_activation(server.id)
    return _summary(server, sup, session, copy_base_url(request))


@router.get("/servers/{server_id}", response_model=ServerDetail)
async def get_server(
    server_id: str,
    request: Request,
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
    include_document: bool = Query(default=False),
):
    server = _visible(principal, session, server_id)
    detail = _detail(
        server,
        request.app.state.supervisor,
        session,
        copy_base_url(request),
        include_document=include_document,
    )
    detail.tools = [
        {**tool, "comparison_scope": scope}
        if (scope := _comparison_scope(server, tool, principal)) else tool
        for tool in detail.tools
    ]
    return detail



@router.get("/servers/{server_id}/usage", response_model=ServerUsage)
async def get_server_usage(
    server_id: str,
    response: Response,
    days: int = Query(default=7, ge=1, le=usage.MAX_DAYS),
    principal: Principal = Depends(current_principal),
):
    """Call counters for one server: totals, per tool, and a series to chart.

    Pending counts are flushed first so a call made seconds ago is already
    visible — a stats page that lags its own traffic by a flush interval reads
    as broken, and this is a rare, operator-driven read.

    Like the instance-wide endpoint, the aggregation runs off the event loop in a
    worker with its own session: these are synchronous SQLite scans, and the same
    loop serves `/s` proxy traffic and supervision. Visibility is re-checked there
    against a REFRESHED principal, because the flush is awaited first and an owner
    reassignment, a demotion, or a revocation of this request's own token can land
    while it waits.

    `no-store` because the body is scoped to WHO asked: a member sees only the
    servers they own, so a cached copy could be replayed to a different
    principal on a shared browser or by an intermediary."""

    def _compute() -> tuple[str, dict]:
        with Session(get_engine()) as session:
            server = _visible(_fresh(session, principal), session, server_id)
            return server.id, usage.server_usage(session, server.id, days=days)

    await usage.flush()
    resolved_id, payload = await asyncio.to_thread(_compute)
    response.headers["Cache-Control"] = "no-store"
    return ServerUsage(server_id=resolved_id, **payload)


@router.patch("/servers/{server_id}", response_model=ServerSummary)
async def update_server(
    server_id: str,
    payload: ServerUpdate,
    request: Request,
    if_unprotected_running: bool = False,
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
):
    existing_row = _visible(principal, session, server_id)
    provided = payload.model_dump()
    changes = {k: v for k, v in provided.items() if v is not None}

    # Ownership reassignment is admin-only and handled OUTSIDE the config write
    # (owner is identity, not launch config): pop it here, apply after the PATCH.
    owner_change_requested = "owner_id" in payload.model_fields_set
    new_owner = changes.pop("owner_id", None)
    # Captured NOW: _write's expire_all invalidates existing_row, so a later
    # attribute read would lazily reload the POST-transfer owner and the
    # cancellation guard below would never see a change.
    owner_at_entry = existing_row.owner_id
    if owner_change_requested:
        if not principal.is_admin:
            raise HTTPException(status_code=403, detail="only admins may reassign owners")
        if existing_row.runner == BUILTIN_RUNNER:
            # An owner gets lifecycle access, and this row's enabled flag IS the
            # admin-only control_mcp setting.
            raise HTTPException(
                status_code=400, detail="the built-in mcpelevator server stays admin-owned"
            )
        if new_owner is not None and repo.get_user(session, new_owner) is None:
            raise HTTPException(status_code=400, detail=f"unknown user {new_owner!r}")

    # Runner policy on edit (fast pre-check; re-run inside the serialized write): a
    # member without local-runner permission may still start/stop a local server an
    # admin provisioned for them, but must not shape WHAT it executes — changing
    # anything launch-affecting on (or converting a server into) a local runner
    # requires the permission.
    if _launch_touched(existing_row, changes):
        policy.require_runner_allowed(principal, changes.get("runner", existing_row.runner))
    # The generic None-drop implements partial PATCH, but it also swallows an *explicit*
    # null on the nullable OAuth client fields — so clearing a static client id/secret to
    # fall back to Dynamic Client Registration would be silently ignored. Preserve those
    # when the client actually sent them (model_fields_set) so null means "clear" (and,
    # for idle_timeout_s and the startup timeouts, "inherit the global default"; for the
    # health check fields, "no check").
    for key in (
        "oauth_client_id",
        "oauth_client_secret",
        "idle_timeout_s",
        "start_timeout_s",
        "repo_build_timeout_s",
        "health_check_tool",
        "health_check_arguments",
        "health_check_command",
        "health_check_interval_s",
    ):
        if key in payload.model_fields_set:
            changes[key] = provided[key]

    auth_changed = "auth_provider" in changes
    sup = request.app.state.supervisor

    personal_transfer = owner_change_requested and new_owner != owner_at_entry and profile_key(existing_row)
    original_binding = existing_row.owner_generation, existing_row.config_hash

    def transfer_authority():
        session.expire_all()
        fresh = _fresh(session, principal)
        if not fresh.is_admin:
            raise HTTPException(403, "only admins may reassign owners")
        current = _visible(fresh, session, server_id)
        if (current.owner_generation, current.config_hash) != original_binding:
            raise HTTPException(409, "The Server changed during transfer.")
        if new_owner is not None and repo.get_user(session, new_owner) is None:
            raise HTTPException(400, "The new owner no longer exists.")
        return current

    def _write():
        """The whole PATCH as ONE serialized write under a single hold of the config
        write lock (reentrant — update_server re-enters it). ALL authorization is
        re-validated inside against check-time state, because the transitions that
        could invalidate the fast pre-checks above (owner reassignment, user
        deletion, a demotion or permission revocation) each commit under this same
        lock: visibility (a just-reassigned-away server 404s instead of being
        edited by its former owner), the local-runner permission (against the
        REFRESHED principal), and — for an owner change — the target user's
        existence BEFORE the config commit, so a user deleted since the pre-check
        rejects the PATCH with nothing applied. Revoke-then-set for the former
        owner's tokens: an interruption leaves the old owner minus some tokens
        (they can re-mint), never a transferred server whose former owner still
        holds live tokens."""
        with service.config_write_lock():
            # Drop every pre-lock snapshot: the session's identity map would
            # otherwise satisfy the re-reads below from cached instances, and the
            # whole point is to observe state committed while we waited.
            session.expire_all()
            fresh = _fresh(session, principal)
            current = policy.require_visible_server(
                fresh, repo.get_server(session, server_id)
            )
            if if_unprotected_running:
                provider = provider_name(current, runtime_settings.default_auth_provider(session))
                accepts = _accepts_unauthenticated_requests(
                    current, provider, control_enforced=enforcement_enabled(session)
                )
                state, *_, startup = _observed_state(current, sup, session)
                if not accepts or state != "running" or startup is not None:
                    raise HTTPException(409, "Server is no longer running without authentication.")
            # Baselines for the post-write cleanup decisions, captured from the
            # LOCKED row — a pre-lock snapshot could belong to a state another
            # PATCH already changed, and misattributing that request's OAuth
            # reconfiguration to this one would wipe a freshly obtained
            # credential this PATCH never touched.
            # Whether this editor can already run code here (and so read env.key): only
            # one who can't is asked for kept secrets when moving their destination.
            runs_code = policy.can_use_runner(fresh, "command")
            before_sig = _oauth_signature(current)
            before_hash = current.config_hash
            if _launch_touched(current, changes):
                policy.require_runner_allowed(
                    fresh, changes.get("runner", current.runner)
                )
            if not owner_change_requested:
                return (
                    service.update_server(
                        session, server_id, changes, editor_runs_code=runs_code
                    ),
                    before_sig,
                    before_hash,
                )
            # The owner-transfer branch is admin-only — re-judged on the REFRESHED
            # principal: the entry-time is_admin check can be outrun by a demotion
            # committing while this request waited for the lock, and a now-member
            # (who may still own the server, passing the visibility check above)
            # must not execute the transfer.
            if not fresh.is_admin:
                raise HTTPException(status_code=403, detail="only admins may reassign owners")
            if new_owner is not None and repo.get_user(session, new_owner) is None:
                raise ValueError(f"unknown user {new_owner!r}")
            if current.owner_id != new_owner and profile_key(current):
                if not personal_transfer:
                    raise HTTPException(409, "Account setup changed. Retry the transfer.")
                transfer_authority()
                next_server = current.model_copy(update={
                    "owner_id": new_owner, "owner_generation": current.owner_generation + 1,
                })
                env = changes.get("env", sealed.masked(current.env))
                changes["env"] = {**env, personal_transfer: profile_for(next_server)}
                current.account_profile_env = personal_transfer
                service.set_enabled(session, server_id, False)
            updated = service.update_server(
                session, server_id, changes, editor_runs_code=runs_code
            )
            old_owner = current.owner_id
            if old_owner is not None and old_owner != new_owner:
                # Revoke this owner's Server tokens on transfer. Other issuers'
                # tokens retain their ordinary scope. Personal reads separately
                # require the token issuer to be the current named owner.
                stale = [
                    t.id
                    for t in repo.list_tokens(session)
                    if t.user_id == old_owner and t.scope == server_id
                ]
                repo.delete_tokens_by_ids(session, stale)
            # Owner is identity, applied via its own narrow writer (no updated_at
            # bump, no config_hash change, no bridge bounce).
            repo.set_owner(session, server_id, new_owner)
            updated.owner_id = new_owner
            return updated, before_sig, before_hash

    try:
        # Threadpool: see create_server — the recomputed config_hash is a scrypt
        # derivation, and the config write lock is a threading lock shared with bulk
        # imports — neither may sit on the event loop.
        transition = (
            request.app.state.groups.auth_transition() if auth_changed else nullcontext()
        )
        async with transition:
            if personal_transfer:
                transfer_authority()
                cancel_viewer = getattr(request.app.state, "cancel_account_viewer", None)
                async with transferring(server_id, cancel_viewer):
                    server, before_sig, before_hash = await transfer_account(
                        sup, session, server_id, transfer_authority, _write
                    )
            else:
                server, before_sig, before_hash = await run_in_threadpool(_write)
            if owner_change_requested and owner_at_entry != new_owner:
                # A pending upstream-OAuth authorization belongs to the FORMER
                # owner's browser session: cancel it so its public callback can't
                # later promote their grant onto the just-transferred server.
                # Cancelled only AFTER the locked reauthorization committed the
                # transfer — a PATCH that _write rejects (demoted caller, vanished
                # target user) must not abort the current owner's sign-in as a
                # side effect — and on the event loop, where the flow's asyncio
                # task lives. The flow that ran during the write window is already
                # blocked from promoting by its owner-snapshot binding. Stored
                # tokens are left in place — transferring a working server,
                # credentials included, is the admin's deliberate choice
                # (disconnect first to hand it over cold).
                oauth_flow.cancel_pending(server_id)
            # Remove the old endpoint before an auth transition can publish group
            # routes under the new policy. _stop pops the endpoint before waiting for
            # process teardown, so no request can enter with stale credentials.
            oauth_changed = before_sig != _oauth_signature(server)
            if oauth_changed:
                oauth_flow.cancel_pending(server_id)
                await sup.stop(server_id)
                ServerTokenStorage(server_id).clear()

            if "slug" in changes:
                # Re-point a running unit's proxy routing without a restart (config_hash
                # excludes slug, so the reconciler won't do it).
                sup.rename_slug(server_id, server.slug)
            if server.enabled and before_hash != server.config_hash:
                sup.request_activation(server_id)
            else:
                sup.nudge()
    except KeyError:
        raise HTTPException(status_code=404, detail="server not found")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    finally:
        if auth_changed:
            await resync_groups(request)

    owner_changed = owner_change_requested and owner_at_entry != new_owner
    if not auth_changed and (owner_changed or changes.keys() & {"mcp_http", "slug"}):
        await resync_groups(request)  # membership/namespace changed — no async gap
    return _summary(server, sup, session, copy_base_url(request))


def _prune_then_delete(session: Session, server_id: str, principal: Principal) -> bool:
    """Prune the server from every group's explicit member list, then delete the row —
    both under a SINGLE hold of the config write lock. Run in the threadpool by the
    caller, never on the event loop: prune_server and service.delete_server each take
    that lock, and a bulk import holding it while deriving scrypt hashes would otherwise
    stall the loop (and all proxy/API traffic) here.

    Visibility is RE-CHECKED here, inside the lock, against the refreshed principal:
    the handler's entry check precedes an await (the process stop), and an owner
    reassignment committing in that gap — under this same lock — must make the former
    owner's delete 404, not destroy the new owner's server. (The already-issued stop is
    a benign blip: desired state is untouched, so the reconciler restarts the bridge.)

    Prune FIRST so an interruption between the two commits leaves a benign state — the
    row lingers but no group references a missing id (which validate_at_startup would
    refuse to boot on), and a retried delete completes it. Holding the lock across BOTH
    also closes the window where a concurrent group write could re-add this server after
    the prune but before the delete. The lock is reentrant, so the inner acquisitions in
    prune_server / delete_server are cheap no-ops. A no-op prune for a nonexistent id.
    Returns False when the server doesn't exist or isn't visible (-> 404 either way)."""
    with service.config_write_lock():
        session.expire_all()  # re-reads must see state committed while we waited
        current = repo.get_server(session, server_id)
        if current is None:
            return False
        fresh = principal_mod.refresh(session, principal)
        if fresh is None or not policy.can_view_server(fresh, current):
            return False
        group_registry.prune_server(session, server_id)
        deleted = service.delete_server(session, server_id)
    if deleted:
        # Counters for this server are still accumulating in memory; drop them so
        # the next flush doesn't write back rows the delete just removed. (The
        # flush itself also refuses rows for servers that no longer exist — this
        # is the cheap half, that one closes the race.)
        usage.forget(server_id)
    return deleted


@router.delete("/servers/{server_id}", status_code=204)
async def delete_server(
    server_id: str,
    request: Request,
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
):
    if _visible(principal, session, server_id).runner == BUILTIN_RUNNER:
        raise HTTPException(
            status_code=409,
            detail="the built-in mcpelevator server can't be deleted, disable it instead",
        )
    sup = request.app.state.supervisor
    sup.cancel_activation_request(server_id)
    await sup.stop(server_id)  # tear down the process before removing desired state
    # Prune + delete in the worker thread (see _prune_then_delete): both take the config
    # write lock, so the wait must not sit on the event loop.
    if not await run_in_threadpool(_prune_then_delete, session, server_id, principal):
        raise HTTPException(status_code=404, detail="server not found")
    # The stop above ran while the row still existed, so a reconcile pass could have
    # consumed a queued activation (an operator restart) in the gap and relaunched the
    # server before this delete committed. Cancel and stop again now that the row is
    # gone: both are no-ops in the common case, and they close that window here rather
    # than leaving a process for a deleted server running until the next sweep.
    sup.cancel_activation_request(server_id)
    # In a ``finally``: the row is already gone, so a teardown that raises here can't be
    # retried through this endpoint (a second DELETE 404s at its lookup) and would strand
    # the credential file and leave the deleted server mounted in its groups. The
    # supervisor keeps a unit whose stop failed and retries it each sweep, so the process
    # is still converged — but this cleanup only ever runs here, so it runs either way.
    try:
        await sup.stop(server_id)
    finally:
        # Cancel any in-flight authorization and drop stored upstream OAuth credentials for
        # this (now-deleted) server — otherwise a late callback could re-promote tokens and
        # leave an orphan credential file on disk for a server that no longer exists.
        # ``deleted=True`` so the waiting callback reports "server deleted" rather than
        # sending the operator to inspect a configuration that is gone.
        oauth_flow.cancel_pending(server_id, deleted=True)
        ServerTokenStorage(server_id).clear()
        await resync_groups(request)
        # A repository server's checkout (and its build) can be large; it's keyed by the
        # deleted id, so nothing else would ever reuse or remove it. Last, and best-effort,
        # so a filesystem hiccup can't skip the group resync above.
        await run_in_threadpool(repo_checkout.remove_checkout, get_settings().data_dir, server_id)
        # Same for its cache directory (models, browsers): keyed by the id, so orphaned.
        await run_in_threadpool(server_cache.remove_cache, get_settings().data_dir, server_id)
    return Response(status_code=204)


@router.get("/servers/{server_id}/mcpb")
async def download_mcpb(
    server_id: str,
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
):
    """Download the server's launch spec as a ``.mcpb`` bundle (see app.mcpb).

    Generated per request from the row — the DB stays the single source of
    truth. 400 for a remote server (nothing to run locally)."""
    server = _visible(principal, session, server_id)
    runtime = repo.get_runtime(session, server.id)
    # Only a list probed from THIS launch spec: right after an edit the cache still
    # describes the old command until the reconciler replaces the unit (#206).
    fresh = runtime is not None and runtime.tools_config_hash == server.config_hash
    try:
        data = mcpb.bundle(server, runtime.tools if fresh else None)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return Response(
        content=data,
        media_type="application/octet-stream",
        # slug is validated url-safe at the service boundary, so it's header-safe here.
        headers={"Content-Disposition": f'attachment; filename="{server.slug}.mcpb"'},
    )


def _oauth_callback_url(request: Request) -> str:
    """The public URL the upstream redirects the operator's browser back to after
    sign-in. Built from the same base as the copy-menu links so it matches the host
    the operator actually reached us on (and the operator-declared public URL when
    set), with the reverse-proxy https upgrade (``oauth_public_base``). The flow
    derives the CIMD client-metadata URL from this same value, so the document the
    provider fetches and the redirect URI it validates always share one base."""
    return f"{oauth_public_base(request)}/api/oauth/callback"


@router.post("/servers/{server_id}/oauth/authorize")
async def start_oauth(
    server_id: str,
    request: Request,
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
):
    """Begin the interactive OAuth flow for a remote server: contact the upstream,
    register/discover, and return the provider authorization URL for the SPA to send
    the browser to. The operator finishes at ``/api/oauth/callback``."""
    server = _visible(principal, session, server_id)
    if server.runner != "remote" or not server.oauth:
        raise HTTPException(status_code=400, detail="this server does not use OAuth")
    try:
        url = await oauth_flow.begin_authorization(server, callback_url=_oauth_callback_url(request))
    except oauth_flow.OAuthBeginError as exc:
        # Already an operator-facing message with the right status (e.g. a 429 when the
        # upstream rate-limits client registration) — surface it verbatim.
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    except Exception as exc:  # discovery/registration failure or timeout
        raise HTTPException(status_code=502, detail=f"could not start OAuth: {exc}") from exc
    return {"authorize_url": url}


@router.post("/servers/{server_id}/oauth/disconnect", response_model=ServerDetail)
async def disconnect_oauth(
    server_id: str,
    request: Request,
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
):
    """Forget the stored upstream tokens so the operator can re-authenticate from
    scratch (e.g. to switch accounts). A running bridge holds its access token in
    memory, so an enabled server is restarted immediately: it re-reads the now-empty
    store and stops serving with the revoked credential until re-authenticated."""
    server = _visible(principal, session, server_id)
    # Only a remote OAuth server has anything to disconnect; reject others so a stale UI
    # action or stray API call can't bounce an unrelated running server.
    if server.runner != "remote" or not server.oauth:
        raise HTTPException(status_code=400, detail="this server does not use OAuth")
    sup = request.app.state.supervisor
    # Cancel any in-flight authorization first: otherwise a callback for that parked flow
    # could land after the clear and re-promote tokens, silently re-authenticating the
    # server the operator just disconnected. ``superseded=True`` because nothing about the
    # configuration changed — the operator ended this sign-in themselves, so the remedy is
    # to start again, not to go looking for what moved.
    oauth_flow.cancel_pending(server_id, superseded=True)
    # STOP the bridge before clearing: a running bridge may have an in-flight refresh whose
    # set_tokens() would otherwise recreate the file after clear(), and the nudge would then
    # restart the server with fresh credentials despite the UI reporting it disconnected.
    # Unconditional — sup.stop is idempotent, and gating on ``enabled`` would miss a bridge
    # still winding down from a just-toggled row.
    await sup.stop(server_id)

    def _clear_if_still_visible() -> bool:
        """Re-validate ownership AFTER the awaited stop, under the config write lock:
        transfer intentionally preserves the stored upstream credential, so an owner
        reassignment landing in the stop gap must make the former owner's disconnect
        404 instead of wiping the new owner's token file."""
        with service.config_write_lock():
            session.expire_all()
            fresh = principal_mod.refresh(session, principal)
            current = repo.get_server(session, server_id)
            if fresh is None or current is None or not policy.can_view_server(fresh, current):
                return False
            ServerTokenStorage(server_id).clear()
            return True

    if not await run_in_threadpool(_clear_if_still_visible):
        sup.nudge()  # bring the stopped bridge back — its credentials are untouched
        raise HTTPException(status_code=404, detail="server not found")
    # Rebuild the response from a row re-read AND re-authorized after the awaited
    # work: the detail body carries command/env/OAuth config, and a transfer
    # committing after the lock released must not have that leak to the former
    # owner via the pre-fetched object.
    session.expire_all()
    server = _visible(principal, session, server_id)
    # The server stays enabled, so the reconciler restarts it; with no tokens it can't
    # authenticate upstream and surfaces as needing re-auth — the intended "disconnected"
    # state (matches the connect path, which also restarts to pick up fresh tokens).
    if server.enabled:
        sup.request_activation(server_id)
    return _detail(server, sup, session, copy_base_url(request))


_HTTP_METHODS = {"get", "put", "post", "delete", "options", "head", "patch", "trace"}


def _openapi_preview(command: str, document: str) -> OpenapiPreview:
    # Lazy, like the registry: importing the bridge module patches FastMCP's OpenAPI tool,
    # which only the bridge serves. The control plane just borrows the fetch and parser.
    import httpx

    from app.bridge import openapi as bridge_openapi

    try:
        if document.strip():
            raw, served_from = document.encode(), ""
            if len(raw) > bridge_openapi.MAX_DOCUMENT_BYTES:
                raise bridge_openapi.DocumentError(
                    f"OpenAPI document is larger than "
                    f"{bridge_openapi.MAX_DOCUMENT_BYTES // (1024 * 1024)} MiB"
                )
        else:
            # No headers: the preview never sends the API's credentials anywhere, so a
            # document behind the API's own auth can't be previewed (the bridge can).
            raw, served_from = bridge_openapi.fetch_document(command.strip(), {})
        doc = bridge_openapi.parse_document(raw)
        info = doc.get("info") if isinstance(doc.get("info"), dict) else {}
        operations = sum(
            1
            for item in (doc.get("paths") or {}).values()
            if isinstance(item, dict)
            for method in item
            if method in _HTTP_METHODS
        )
    except (httpx.HTTPError, ValueError) as exc:  # DocumentError is a ValueError
        return OpenapiPreview(error=str(exc)[:300])
    preview = OpenapiPreview(title=str(info.get("title") or ""), operations=operations)
    try:
        preview.base_url = bridge_openapi.resolve_base_url(doc, served_from, None)
    except ValueError as exc:  # e.g. a relative entry in a pasted document
        preview.error = str(exc)
    return preview


@router.post("/openapi/preview", response_model=OpenapiPreview)
async def preview_openapi(
    payload: OpenapiPreviewRequest,
    principal: Principal = Depends(current_principal),
):
    """What an openapi server would call before it's saved: the base URL its document
    names, so the form can show it (and the operator can see it isn't their own host)."""
    policy.require_runner_allowed(principal, "openapi")
    if not payload.openapi_document.strip() and not payload.command.strip().startswith(
        ("http://", "https://")
    ):
        raise HTTPException(status_code=400, detail="give the document's http(s) URL or the document")
    return await run_in_threadpool(_openapi_preview, payload.command, payload.openapi_document)


def _graphql_preview(command: str, args: list[str], document: str) -> GraphqlPreview:
    from app.bridge import graphql as bridge_graphql

    urls = [a.strip() for a in args if a.strip()]
    # The same source rules a save applies (registry.service.normalize_graphql), so the
    # preview never shows tools for a configuration that can't be saved. The endpoint can
    # still be blank while a pasted schema is previewed: the form fills it in after.
    if len(urls) > 1:
        return GraphqlPreview(error="a graphql server takes at most one schema URL")
    if urls and document.strip():
        return GraphqlPreview(
            error="a graphql server takes its schema from a URL or from the schema itself, not both"
        )
    schema_url = urls[0] if urls else ""
    try:
        if document.strip():
            schema = bridge_graphql.parse_schema(document)
        elif schema_url:
            # No headers, as for an OpenAPI document: the preview never sends the API's
            # credentials anywhere.
            schema = bridge_graphql.parse_schema(
                bridge_graphql.fetch_schema_url(schema_url, command.strip(), {})
            )
        else:
            schema = bridge_graphql.parse_schema(
                bridge_graphql.introspect(command.strip(), {})
            )
    except ValueError as exc:  # SchemaError is a ValueError
        message = str(exc)
        if not document.strip():
            message += " (the preview sends no headers; the server sends its own when it starts)"
        return GraphqlPreview(error=message[:400])
    return GraphqlPreview(
        queries=sorted(schema.query_type.fields) if schema.query_type else [],
        mutations=sorted(schema.mutation_type.fields) if schema.mutation_type else [],
        subscriptions=len(schema.subscription_type.fields) if schema.subscription_type else 0,
    )


@router.post("/graphql/preview", response_model=GraphqlPreview)
async def preview_graphql(
    payload: GraphqlPreviewRequest,
    principal: Principal = Depends(current_principal),
):
    """What a graphql server would serve before it's saved: one tool per query and
    mutation field. Reads the pasted schema, the schema URL, or introspects the endpoint."""
    policy.require_runner_allowed(principal, "graphql")
    if not payload.graphql_schema.strip():
        target = next((a for a in payload.args if a.strip()), "") or payload.command
        if not target.strip().startswith(("http://", "https://")):
            raise HTTPException(
                status_code=400,
                detail="give the endpoint's http(s) URL, a schema URL, or the schema itself",
            )
    return await run_in_threadpool(
        _graphql_preview, payload.command, payload.args, payload.graphql_schema
    )


@router.post("/servers/{server_id}/clone", response_model=ServerSummary, status_code=201)
async def clone_server(
    server_id: str,
    request: Request,
    payload: ServerClone = Body(default_factory=ServerClone),
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
):
    """Duplicate a server's config into a new, disabled server (a fresh id + unique
    slug). The operator reviews/edits the copy, then enables it."""
    src = _visible(principal, session, server_id)
    # Cloning IS creating: the same runner policy applies (fast pre-check here,
    # re-run against check-time state inside the serialized write below), and the
    # cloner owns the copy.
    policy.require_runner_allowed(principal, src.runner)

    def _clone():
        with service.config_write_lock():
            session.expire_all()  # re-reads must see state committed while we waited
            fresh = _fresh(session, principal)
            current = policy.require_visible_server(
                fresh, repo.get_server(session, server_id)
            )
            policy.require_runner_allowed(fresh, current.runner)
            return service.clone_server(
                session, server_id, name=payload.name, owner_id=principal.user_id
            )

    try:
        # Threadpool: see create_server — the clone's config_hash is a scrypt derivation.
        server = await run_in_threadpool(_clone)
    except KeyError:
        raise HTTPException(status_code=404, detail="server not found")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    # Clone is created disabled; nothing to reconcile until the user enables it.
    return _summary(server, request.app.state.supervisor, session, copy_base_url(request))


@router.post("/servers/{server_id}/enable", response_model=ServerSummary)
async def enable_server(
    server_id: str,
    request: Request,
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
):
    existing = _visible(principal, session, server_id)
    was_enabled = bool(existing.enabled)
    try:
        # Threadpool: set_enabled takes the registry write lock, and an import in a worker
        # can hold that lock across many derivations — don't wait for it on the event loop.
        server = await run_in_threadpool(_set_enabled_visible, session, server_id, principal, True)
    except KeyError:
        raise HTTPException(status_code=404, detail="server not found")
    except ValueError as exc:
        # e.g. enabling a docker server while the (root-equivalent) docker runner is off.
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    sup = request.app.state.supervisor
    if not was_enabled:
        sup.request_activation(server_id)
    else:
        sup.nudge()
    return _summary(server, sup, session, copy_base_url(request))


@router.post("/servers/{server_id}/disable", response_model=ServerSummary)
async def disable_server(
    server_id: str,
    request: Request,
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
):
    _visible(principal, session, server_id)
    try:
        # Threadpool: see enable_server — the lock wait must not block the loop.
        server = await run_in_threadpool(_set_enabled_visible, session, server_id, principal, False)
    except KeyError:
        raise HTTPException(status_code=404, detail="server not found")
    sup = request.app.state.supervisor
    sup.cancel_activation_request(server_id)
    sup.nudge()
    return _summary(server, sup, session, copy_base_url(request))


@router.post("/servers/{server_id}/retry", response_model=ServerSummary)
async def retry_server(
    server_id: str,
    request: Request,
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
):
    server = _visible(principal, session, server_id)
    if not server.enabled:
        raise HTTPException(status_code=409, detail="disabled servers cannot be retried")
    sup = request.app.state.supervisor
    state, _, _, _, _, startup_status = _live_state(server, sup, session)
    if startup_status is not None or state not in ("failed", "unhealthy"):
        raise HTTPException(status_code=409, detail="server is not in a retryable state")
    # Re-validate against the committed row at the LAST decision point — inside the
    # supervisor's unit lock, just before it stops the unit: retry isn't a DB write
    # (the config lock doesn't govern it), so this hook is what keeps a former
    # owner's queued retry from bouncing a just-reassigned server.
    def _authorize() -> None:
        if not _visible_now(server_id, principal):
            raise HTTPException(status_code=404, detail="server not found")

    if not await sup.retry(server_id, authorized=_authorize):
        raise HTTPException(status_code=409, detail="server is no longer retryable")
    return _summary(server, sup, session, copy_base_url(request))


@router.post("/servers/{server_id}/restart", response_model=ServerSummary)
async def restart_server(
    server_id: str,
    request: Request,
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
):
    """Bounce a running (or idle, or failed) server without changing its config.

    The operator's "pick up the upstream's new tools" button: the bridge is stopped and
    re-activated, so discovery re-runs and every surface (MCP, REST, the group hub)
    re-reads the tool list. Unlike ``retry`` it has no state precondition — only a
    DESIRED (enabled) server can be restarted, since a disabled one has nothing to bounce
    and Start is the action for it.
    """
    server = _visible(principal, session, server_id)
    if not server.enabled:
        raise HTTPException(status_code=409, detail="disabled servers cannot be restarted")
    sup = request.app.state.supervisor

    # Re-validate against the COMMITTED row at the supervisor's decision points — a
    # restart isn't a DB write (the config lock doesn't govern it), so this is what keeps
    # a former owner's queued restart from bouncing a just-reassigned server, and what
    # keeps a disable that commits while the stop awaits teardown from being followed by
    # a fresh activation this endpoint promised not to queue.
    def _authorize() -> None:
        visible, enabled = _visible_enabled_now(server_id, principal)
        if not visible:
            raise HTTPException(status_code=404, detail="server not found")
        if not enabled:
            # A post-stop denial leaves the server stopped, which is exactly the desired
            # state the concurrent disable just wrote — no fresh activation is queued.
            raise HTTPException(status_code=409, detail="disabled servers cannot be restarted")

    await sup.restart(server_id, authorized=_authorize)
    return _summary(server, sup, session, copy_base_url(request))


@router.post("/servers/{server_id}/cache/clear", response_model=CacheCleared)
async def clear_server_cache(
    server_id: str,
    request: Request,
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
):
    """Delete a local server's cache directory (``<data_dir>/cache/<id>``: its
    XDG_CACHE_HOME and Playwright browsers, app.runners.cache) — e.g. a model download
    cached corrupt. The directory is deleted while the server is stopped, inside the
    supervisor's unit lock, so neither the bridge's child nor a setup script is writing
    into it: an enabled server goes through ``Supervisor.restart`` (stop, delete, queue a
    fresh activation, which re-downloads), a disabled one is only stopped-and-deleted.
    Same authorization as restart; 400 for a runner without a per-server cache."""
    server = _visible(principal, session, server_id)
    if not server_cache.has_cache(server.runner):
        raise HTTPException(
            status_code=400,
            detail="only local servers (npx, uvx, command) have a per-server cache",
        )
    sup = request.app.state.supervisor
    data_dir = get_settings().data_dir
    freed = 0

    async def _wipe() -> None:
        nonlocal freed
        try:
            # A repo server's post-clone script may be what filled the cache (e.g.
            # `npx playwright install chromium`); drop its build stamp so the next
            # activation reruns it instead of skipping an unchanged commit + script.
            # First: a delete that then fails partway must still leave it rerunning.
            await run_in_threadpool(
                repo_checkout.stamp_path(data_dir, server_id).unlink, missing_ok=True
            )
            freed = await run_in_threadpool(server_cache.clear_cache, data_dir, server_id)
        except (OSError, ValueError) as exc:
            raise HTTPException(status_code=500, detail=f"cache could not be cleared: {exc}")

    restarted = bool(server.enabled)
    if restarted:
        # The restart route's own re-validation, at the supervisor's decision points.
        def _authorize() -> None:
            visible, enabled = _visible_enabled_now(server_id, principal)
            if not visible:
                raise HTTPException(status_code=404, detail="server not found")
            if not enabled:
                # Disabled while the stop awaited teardown: the stop stands (it's the
                # desired state now) and the clear goes ahead without a restart.
                raise _DisabledMidway()

        try:
            await sup.restart(server_id, authorized=_authorize, while_stopped=_wipe)
        except _DisabledMidway:
            restarted = False
    if not restarted:
        async def _wipe_if_visible() -> None:
            if not _visible_now(server_id, principal):
                raise HTTPException(status_code=404, detail="server not found")
            await _wipe()

        def _authorize_stop() -> None:
            # Before the stop, inside the unit lock: an owner reassignment, or the server
            # being enabled and started, while this waited must not let the clear
            # interrupt a unit it no longer has the right to (or would leave stopped).
            visible, enabled = _visible_enabled_now(server_id, principal)
            if not visible:
                raise HTTPException(status_code=404, detail="server not found")
            if enabled:
                raise HTTPException(
                    status_code=409,
                    detail="the server was enabled meanwhile; clear its cache again",
                )

        await sup.stop(server_id, while_stopped=_wipe_if_visible, authorized=_authorize_stop)
    session.expire_all()
    current = _visible(principal, session, server_id)
    return CacheCleared(
        freed_bytes=freed,
        restarted=restarted,
        server=_summary(current, sup, session, copy_base_url(request)),
    )


class _DisabledMidway(Exception):
    """A cache clear's server was disabled while its unit stopped (see above)."""


@router.post("/servers/import", response_model=ImportResult, status_code=201)
async def import_servers(
    request: Request,
    payload: dict = Body(...),
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
):
    """Bulk-create from a standard mcpServers JSON config, or from a document
    ``GET /servers/export`` wrote (told apart by its ``format``). Imported servers are
    disabled by default — the user reviews, then enables. The importer owns every
    created row; local-runner entries a restricted member may not create land in
    ``skipped`` (per entry), so their remote entries still import."""
    def _import():
        # allow_local is derived from the REFRESHED principal inside the lock (the
        # lock import_mcp_servers re-enters), so a permission revocation committed
        # while this request queued is observed, not the entry-time snapshot.
        with service.config_write_lock():
            session.expire_all()
            fresh = _fresh(session, principal)
            importer = (
                portable.import_servers if portable.is_portable(payload)
                else service.import_mcp_servers
            )
            return importer(
                session,
                payload,
                owner_id=principal.user_id,
                allow_local=policy.can_use_runner(fresh, "npx"),
            )

    try:
        # Threadpool: a bulk import derives one scrypt config_hash per server — N stacked
        # derivations must not sit on the event loop.
        created, skipped, warnings = await run_in_threadpool(_import)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    sup = request.app.state.supervisor
    base = copy_base_url(request)
    return ImportResult(
        created=[_summary(s, sup, session, base) for s in created],
        skipped=[ImportSkipped(**s) for s in skipped],
        warnings=[ImportWarning(**w) for w in warnings],
    )


async def _call_bridge_tool(
    url: str, name: str, arguments: dict, timeout: float, *, server: Server, headers: dict | None = None
):
    """One playground invocation against a bridge's loopback MCP endpoint.

    A fresh short-lived FastMCP client session per call — matching the bridge's own
    fresh-upstream-session-per-request proxy semantics, so a playground call behaves
    exactly like a real client's. ``raise_on_error=False`` keeps a tool's own failure
    (isError) as data rather than an exception; transport failures still raise.
    Module-level so tests can monkeypatch the bridge hop."""
    async with asyncio.timeout(timeout + 5) as deadline:  # backstop over the per-call timeout
        transport = StreamableHttpTransport(url, headers=headers or {})
        async with Client(transport, timeout=timeout) as client:
            return await observe(
                server.id, server.owner_id, name, "verification",
                client.call_tool(name, arguments, timeout=timeout, raise_on_error=False),
                owner_generation=server.owner_generation, deadline=deadline,
            )


@router.post("/servers/{server_id}/tools/{tool_name}/call", response_model=ToolCallResult)
async def call_server_tool(
    server_id: str,
    tool_name: str,
    request: Request,
    payload: ToolCallRequest = Body(default_factory=ToolCallRequest),
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
):
    """Invoke one tool on a RUNNING server's bridge (the UI playground).

    Runs over the control plane (admin-token gated like every /api server route), so
    trying a tool never needs a data-plane bearer token. MCP error semantics are
    mirrored: a tool's own failure comes back as ``is_error`` in a 200, while an
    unreachable/broken bridge is a 502 and a timeout a 504."""
    server = _visible(principal, session, server_id)
    if server.runner == BUILTIN_RUNNER and principal.session_id is not None:
        # A Sign-in session has no credential to forward, and the cookie never is.
        raise HTTPException(
            status_code=400,
            detail="sign in with a login token to call the built-in server's tools from here",
        )
    sup = request.app.state.supervisor
    unit = sup.unit(server_id)
    if unit is None or unit.state != "running" or unit.port is None:
        raise HTTPException(status_code=409, detail="server is not running")
    # The built-in server's tools authorize as the caller (app.runners.builtin), so
    # its bridge needs the caller's credential: a bearer token, or the Cloudflare
    # Access assertion an OAuth-only client signs in with. No other bridge gets either.
    headers = bridge_caller_headers(server, request)
    extra = {"headers": headers} if headers else {}
    tool = next((t for t in visible_tools(session, server, unit.tools or [])
                 if t.get("name") == tool_name), None)
    if tool is None:
        raise HTTPException(status_code=404, detail=f"tool {tool_name!r} not found")
    scope = _comparison_scope(server, tool, principal)
    if payload.comparison_scope is not None and payload.comparison_scope != scope:
        raise HTTPException(409, "Saved comparison unavailable")
    arguments = payload.arguments
    key = arguments.get("request_id")
    if scope and isinstance(key, str) and 0 < len(key) <= 128:
        if unit.config_hash != server.config_hash:
            raise HTTPException(409, "Saved comparison unavailable")
        # Bind ordinary dashboard calls on the server side. No control credential
        # reaches the publication bridge and the browser scope is never authority.
        arguments = {**arguments, "request_id": comparison_key("playground-job", scope, key)}
    timeout = min(max(float(payload.timeout_s), 1.0), 300.0)
    started = time.monotonic()
    # In-flight bookkeeping for the WHOLE awaited call (like the /s proxy path):
    # a long-running tool execution must not have its bridge quiesced from under
    # it by the idle sweep. request_finished also restarts the idle clock.
    sup.request_started(server_id)
    try:
        result = await _call_bridge_tool(
            f"http://{unit.host}:{unit.port}/mcp", tool_name, arguments, timeout,
            server=server, **extra,
        )
    except (asyncio.TimeoutError, TimeoutError) as exc:
        raise HTTPException(
            status_code=504, detail=f"tool call timed out after {timeout:g}s"
        ) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"tool call failed: {exc}") from exc
    finally:
        sup.request_finished(server_id)
    # A tool call may run for up to 300s — long enough for an owner reassignment
    # to land. Re-validate before RETURNING the output: a former owner must not
    # receive the new owner's server results; the response is discarded with the
    # standard non-visible 404.
    if not _visible_now(server_id, principal):
        raise HTTPException(status_code=404, detail="server not found")
    structured = result.structured_content
    return ToolCallResult(
        is_error=bool(result.is_error),
        content=project_tool_content(
            result.content or [], server, principal, getattr(unit, "config_hash", None)
        ),
        structured_content=structured if isinstance(structured, dict) else None,
        duration_ms=int((time.monotonic() - started) * 1000),
    )


def _sse(obj: dict) -> str:
    return f"data: {json.dumps(obj)}\n\n"


@router.get("/servers/{server_id}/logs")
async def stream_logs(
    server_id: str,
    request: Request,
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
):
    """SSE stream of a server's live bridge logs.

    Replays the current activation's bounded in-memory backlog, then tails new
    lines until the client disconnects or that activation is replaced. Terminal
    activation logs remain available until Retry, edit, disable, or delete.
    404 if the server row doesn't exist (or isn't visible to the caller).
    """
    _visible(principal, session, server_id)
    # Entry checks are done and the stream below never touches this session (it
    # re-validates on its own short-lived ones), so hand the DB connection back
    # NOW instead of at response end — which for an SSE stream is whenever the
    # viewer closes the tab, hours later.
    session.close()

    sup = request.app.state.supervisor
    headers = {
        "Cache-Control": "no-cache",
        "Connection": "keep-alive",
        "X-Accel-Buffering": "no",  # don't let any intermediary buffer the stream
    }

    async def events():
        unit = sup.unit(server_id)
        if unit is None:
            yield _sse({"type": "info", "message": "server not running"})
            return
        # Subscribe BEFORE snapshotting, with no await between: append() runs on
        # this same event loop, so no line can slip in to be missed or duplicated.
        queue = unit.logs.subscribe()
        backlog = unit.logs.snapshot()
        # Ownership can change under a long-lived stream (a transfer doesn't bounce
        # the unit), so visibility is re-validated at most every _RECHECK_S seconds
        # — a former owner's open stream goes quiet and closes shortly after the
        # server changes hands, instead of tailing the new owner's logs forever.
        _RECHECK_S = 5.0
        last_check = time.monotonic()
        try:
            # Re-validate before the FIRST byte, not just on the periodic timer:
            # the entry check preceded response start, and the backlog (which can
            # carry configuration/diagnostic detail) must not reach a caller whose
            # ownership was transferred away in that gap.
            if not _visible_now(server_id, principal):
                return
            for line in backlog:
                yield _sse({"line": line})
            while True:
                if await request.is_disconnected() or sup.unit(server_id) is not unit:
                    break
                if time.monotonic() - last_check > _RECHECK_S:
                    if not _visible_now(server_id, principal):
                        break
                    last_check = time.monotonic()
                try:
                    line = await asyncio.wait_for(queue.get(), timeout=15)
                    yield _sse({"line": line})
                except asyncio.TimeoutError:
                    yield ": ping\n\n"  # heartbeat keeps the connection alive
        finally:
            unit.logs.unsubscribe(queue)

    return StreamingResponse(events(), media_type="text/event-stream", headers=headers)
