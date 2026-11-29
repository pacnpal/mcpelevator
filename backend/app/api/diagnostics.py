"""Operator-initiated checks of one visible Server's direct MCP route."""

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from sqlmodel import Session

from app.api.servers import _live_state
from app.auth.policy import require_visible_server
from app.auth.principal import Principal, current_principal
from app.db import get_session, repo
from app.diagnostics import diagnose, visible_now

router = APIRouter()


@router.post("/servers/{server_id}/diagnostics")
async def check_connection(
    server_id: str,
    request: Request,
    session: Annotated[Session, Depends(get_session)],
    principal: Annotated[Principal, Depends(current_principal)],
):
    server = require_visible_server(principal, repo.get_server(session, server_id))
    state, *_ = _live_state(server, request.app.state.supervisor, session)
    # The control gate shares this dependency. Release its read transaction before I/O.
    session.close()
    report = await diagnose(request, server, principal, state)
    visible_now(session, principal, server_id)
    return report
