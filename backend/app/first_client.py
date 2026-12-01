"""Remember the first accepted client connection beyond usage retention."""

import asyncio
import logging

from sqlmodel import Session
from starlette.requests import Request
from starlette.routing import get_route_path

from app.db import FIRST_CLIENT_PENDING, get_engine, repo
from app.outcomes.member import VERIFICATION_GUARD
from app.runners.builtin import PATH as CONTROL_MCP_PATH, is_internal


def is_client_request(request: Request) -> bool:
    """Classify the canonical route before a mounted app changes its root path."""
    if any(key in request.scope for key in ("mcpe.diagnostic", "mcpe.group_diagnostic", VERIFICATION_GUARD)):
        return False
    path = get_route_path(request.scope)
    if path == CONTROL_MCP_PATH:
        # The built-in bridge performs its own discovery and forwards clients
        # already observed at the direct or group endpoint.
        return request.method in ("GET", "POST") and not is_internal(request)
    match path.split("/"):
        case ["", "s" | "g", name, "mcp"] if name:
            return request.method in ("GET", "POST")
        case ["", "s", name, "rest", tool] if name and tool:
            return request.method == "POST"
    return False


def _persist() -> None:
    with Session(get_engine()) as session:
        repo.setting_set_many(session, {FIRST_CLIENT_PENDING: False})


async def record_connection() -> bool:
    try:
        await asyncio.to_thread(_persist)
        return True
    except Exception:
        # Bookkeeping must never interrupt a client. Retry on its next request.
        logging.getLogger(__name__).exception("Could not persist the first client connection")
        return False
