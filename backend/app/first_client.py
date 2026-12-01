"""Remember the first accepted client connection beyond usage retention."""

import asyncio
import json
import logging

from sqlmodel import Session
from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.routing import get_route_path

from app.db import FIRST_CLIENT_PENDING, get_engine, repo
from app.outcomes.direct import ReplyPrefix
from app.outcomes.member import VERIFICATION_GUARD
from app.runners.builtin import PATH as CONTROL_MCP_PATH, is_internal
from app.usage.attribution import MAX_PARSE_BYTES


def _transport(request: Request) -> str | None:
    """Classify the canonical route before a mounted app changes its root path."""
    if any(key in request.scope for key in ("mcpe.diagnostic", "mcpe.group_diagnostic", VERIFICATION_GUARD)):
        return None
    path = get_route_path(request.scope)
    if path == CONTROL_MCP_PATH:
        # Internal bridge discovery and forwarding already observed at the edge.
        if is_internal(request):
            return None
    else:
        match path.split("/"):
            case ["", "s" | "g", name, "mcp"] if name:
                pass
            case ["", "s", name, "rest", tool] if name and tool:
                return "rest" if request.method == "POST" else None
            case _:
                return None
    return {"GET": "sse", "POST": "rpc"}.get(request.method)


def _envelope(data):
    try:
        value = json.loads(data)
    except (ValueError, RecursionError):
        return {}
    return value if isinstance(value, dict) and value.get("jsonrpc") == "2.0" else {}


class FirstClientObserver:
    """Observe accepted traffic as it passes, without reading ahead of the client."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        state = scope["app"].state
        if not state.first_client_pending or not (transport := _transport(Request(scope))):
            return await self.app(scope, receive, send)

        body = bytearray() if transport == "rpc" else None
        rpc_id = None
        decoder = None

        async def observe_request():
            nonlocal body, rpc_id
            message = await receive()
            if body is not None and message["type"] == "http.request":
                chunk = message.get("body", b"")
                if len(body) + len(chunk) > MAX_PARSE_BYTES:
                    body = None
                else:
                    body.extend(chunk)
                    if not message.get("more_body"):
                        rpc_id = _envelope(body).get("id")
                        body = None
            return message

        def accepted(data):
            reply = _envelope(data)
            return (type(rpc_id) in (str, int) and type(reply.get("id")) is type(rpc_id)
                    and reply["id"] == rpc_id and isinstance(reply.get("result"), dict)
                    and "error" not in reply and "method" not in reply)

        async def observe_response(message):
            nonlocal decoder
            await send(message)
            if not state.first_client_pending:
                return
            if message["type"] == "http.response.start" and 200 <= message["status"] < 300:
                headers = Headers(raw=message["headers"])
                if transport == "rpc":
                    decoder = ReplyPrefix(headers)
                    return
                # Opening a GET event stream is itself a connection.
                media = headers.get("content-type", "").partition(";")[0].strip().lower()
                if transport == "sse" and media != "text/event-stream":
                    return
            elif message["type"] == "http.response.body" and decoder is not None:
                found = any(accepted(event) for event in decoder.feed(message.get("body", b"")))
                if not found and decoder.media == "application/json" and not message.get("more_body"):
                    found = bool(decoder.remaining) and accepted(decoder.buffer)
                if not decoder.remaining or found:
                    decoder = None
                if not found:
                    return
            else:
                return
            if await record_connection():
                state.first_client_pending = False

        await self.app(scope, observe_request, observe_response)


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
