"""Operator-initiated checks of one visible Server's direct MCP route."""

import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlmodel import Session

from app.api.servers import _live_state
from app.auth.policy import require_visible_server
from app.auth.principal import Principal, current_principal
from app.config import get_settings
from app.db import get_session, repo
from app.db.models import utcnow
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
    supervisor = request.app.state.supervisor
    state, *_ = _live_state(server, supervisor, session)
    # The control gate shares this dependency. Release its read transaction before I/O.
    session.close()
    report = await diagnose(request, server, principal, state)
    current = visible_now(session, principal, server_id)
    report["can_wake"] = state == "idle" and current.enabled and supervisor.is_idle(server_id)
    return report


@router.post("/servers/{server_id}/diagnostics/wake")
async def wake_and_recheck(
    server_id: str,
    request: Request,
    session: Annotated[Session, Depends(get_session)],
    principal: Annotated[Principal, Depends(current_principal)],
):
    supervisor = request.app.state.supervisor
    session.close()  # Drop the control gate's snapshot before authorizing activation.
    server = visible_now(session, principal, server_id)
    if (
        not server.enabled
        or supervisor.activation_requested_at(server_id) is not None
        or not supervisor.wake(server_id)
    ):
        raise HTTPException(409, "Only an idle Server can be woken.")

    # A short idle window must not quiesce the bridge mid-recheck and let a
    # duplicate create a second activation while the first request still runs.
    supervisor.request_started(server_id)
    try:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + (server.start_timeout_s or get_settings().start_timeout_s)
        poll_interval = 0.25
        while True:
            server = visible_now(session, principal, server_id)
            state, *_, startup = _live_state(server, supervisor, session)
            session.close()
            if state != "starting":
                break
            # Setup, checkout, readiness and retry backoff each have their own
            # supervisor deadlines. Follow those as the activation progresses.
            if startup and (phase_end := startup.next_retry_at or startup.deadline_at):
                remaining = (phase_end - utcnow()).total_seconds()
                deadline = max(deadline, loop.time() + remaining + poll_interval)
            if loop.time() >= deadline:
                break
            await asyncio.sleep(poll_interval)

        report = await diagnose(request, server, principal, state)
        visible_now(session, principal, server_id)
        return report
    finally:
        supervisor.request_finished(server_id)
