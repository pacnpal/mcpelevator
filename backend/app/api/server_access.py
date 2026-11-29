"""Server authorization shared by the control-plane routers."""

from fastapi import Request
from sqlmodel import Session

from app.auth import cf_access, policy
from app.auth import principal as principal_mod
from app.auth.principal import Principal
from app.db import get_engine, repo
from app.db.models import BUILTIN_RUNNER, Server
from app.runners.builtin import ORIGINAL_HOST_HEADER


def visible_server(
    principal: Principal, session: Session, server_id: str
) -> Server:
    """Resolve + authorize a /servers/{id}-shaped route in one step: a server the
    principal can't see 404s exactly like one that doesn't exist (policy module)."""
    return policy.require_visible_server(principal, repo.get_server(session, server_id))


def visible_enabled_now(server_id: str, principal: Principal) -> tuple[bool, bool]:
    """``(visible, enabled)`` judged on a fresh session (committed truth, no
    request-session identity map). For revalidating after an await — a long playground
    call, a supervisor stop, a live log stream — where an owner reassignment or a
    desired-state toggle may have landed since the entry-time check. Both flags are read
    inside the session, so no caller touches a detached row."""
    with Session(get_engine()) as check:
        row = repo.get_server(check, server_id)
        fresh = principal_mod.refresh(check, principal)
        if row is None or fresh is None or not policy.can_view_server(fresh, row):
            return (False, False)
        return (True, bool(row.enabled))


def visible_now(server_id: str, principal: Principal) -> bool:
    """Is the server visible to the principal RIGHT NOW? (See ``visible_enabled_now``.)"""
    return visible_enabled_now(server_id, principal)[0]


def bridge_caller_headers(server: Server, request: Request) -> dict[str, str]:
    """Only the built-in bridge authorizes MCP operations as the dashboard caller."""
    if server.runner != BUILTIN_RUNNER:
        return {}
    credentials = {
        key: request.headers[key]
        for key in ("authorization", cf_access.HEADER)
        if key in request.headers
    }
    if credentials:
        credentials[ORIGINAL_HOST_HEADER] = request.headers.get("host", "")
    return credentials
