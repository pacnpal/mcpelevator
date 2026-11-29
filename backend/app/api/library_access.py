"""On-demand MCP discovery and bounded previews for the dashboard Library."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import HTTPException, Request
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from mcp.shared.exceptions import MCPError
from mcp.types import METHOD_NOT_FOUND
from sqlmodel import Session

from app.api.server_access import bridge_caller_headers, visible_now, visible_server
from app.auth.principal import Principal

_LIBRARY_TIMEOUT = 15


@asynccontextmanager
async def library_client(
    server_id: str,
    request: Request,
    session: Session,
    principal: Principal,
    *,
    config_hash: str | None = None,
    extensions=(),
) -> AsyncIterator[Client]:
    server = visible_server(principal, session, server_id)
    headers = bridge_caller_headers(server, request)
    session.close()
    supervisor = request.app.state.supervisor
    unit = supervisor.unit(server_id)
    if unit is None or unit.state != "running" or unit.port is None:
        raise HTTPException(status_code=409, detail="server is not running")
    if config_hash is not None and unit.config_hash != config_hash:
        raise HTTPException(status_code=404, detail="resource unavailable")
    process = unit.proc

    def require_current_target() -> None:
        if not visible_now(server_id, principal):
            raise HTTPException(status_code=404, detail="server not found")
        if supervisor.unit(server_id) is not unit or unit.proc is not process:
            raise HTTPException(status_code=409, detail="server restarted, try again")

    supervisor.request_started(server_id)
    try:
        async with asyncio.timeout(_LIBRARY_TIMEOUT):
            transport = StreamableHttpTransport(
                f"http://{unit.host}:{unit.port}/mcp", headers=headers
            )
            async with Client(
                transport, timeout=_LIBRARY_TIMEOUT, extensions=list(extensions)
            ) as client:
                require_current_target()
                yield client
    except Exception as exc:
        require_current_target()
        if isinstance(exc, HTTPException):
            raise
        if isinstance(exc, TimeoutError):
            raise HTTPException(
                status_code=504, detail="library request timed out"
            ) from exc
        if isinstance(exc, MCPError):
            if exc.error.code == METHOD_NOT_FOUND:
                raise HTTPException(
                    status_code=501, detail="server does not support this operation"
                ) from exc
            if exc.error.code == -32002:  # MCP resource not found
                raise HTTPException(
                    status_code=404, detail="resource not found"
                ) from exc
        raise HTTPException(status_code=502, detail="library request failed") from exc
    else:
        require_current_target()
    finally:
        supervisor.request_finished(server_id)
