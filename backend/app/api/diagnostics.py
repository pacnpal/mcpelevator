"""Operator-initiated checks of one visible Server's direct or selected group MCP route."""

import asyncio
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlmodel import Session

from app.account_setup.readiness import add_readiness
from app.api.servers import _live_state
from app.auth.policy import require_visible_server
from app.auth.principal import Principal, current_principal
from app.config import get_settings
from app.db import get_session, repo
from app.db.models import utcnow
from app.diagnostics import VERSION, diagnose, visible_now
from app.group_diagnostics import diagnose_group

router = APIRouter()


@router.post("/servers/{server_id}/diagnostics")
async def check_connection(
    server_id: str,
    request: Request,
    session: Annotated[Session, Depends(get_session)],
    principal: Annotated[Principal, Depends(current_principal)],
    group: str | None = None,
    protocol_revision: Literal["2026-07-28", "2025-11-25"] = "2026-07-28",
):
    server = require_visible_server(principal, repo.get_server(session, server_id))
    supervisor = request.app.state.supervisor
    state, *_ = _live_state(server, supervisor, session)
    # The control gate shares this dependency. Release its read transaction before I/O.
    session.close()
    if group is not None:
        report = await diagnose_group(request, server, principal, state, group, protocol_revision)
    else:
        if protocol_revision != VERSION:
            raise HTTPException(422, "Handshake diagnostics require a selected group.")
        report = await diagnose(request, server, principal, state)
    current = visible_now(session, principal, server_id)
    if group is None:
        add_readiness(report, session, current, principal)
    report["can_wake"] = (
        group is None and state == "idle" and current.enabled and supervisor.is_idle(server_id)
    )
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
    if "group" in request.query_params:
        raise HTTPException(422, "Wake and recheck requires the direct endpoint.")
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
        current = visible_now(session, principal, server_id)
        add_readiness(report, session, current, principal)
        return report
    finally:
        supervisor.request_finished(server_id)
