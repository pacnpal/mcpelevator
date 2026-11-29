"""Observe the member session that actually receives a group tools/call."""

from asyncio import Timeout
from collections.abc import Callable
from dataclasses import dataclass, replace

from fastmcp.client.transports import ClientTransport
from fastmcp.client.transports.base import TransportOptions
from fastmcp.server.dependencies import get_http_request
from mcp import types

from app.account_setup.access import authorize_member
from app.outcomes.calls import observe

VERIFICATION_GUARD = "mcpe.verification_guard"


@dataclass(frozen=True)
class VerificationDispatch:
    """Trusted ASGI scope data for a saved case sent through the group edge."""

    authorize: Callable[[], None]
    deadline: Timeout


class MemberTransport(ClientTransport):
    def __init__(self, transport, server_id, owner_id, owner_generation, *, activation=None, personal=False, available=None):
        self.available = available
        self.personal = personal
        self.transport = transport
        self.legacy_only = transport.legacy_only
        self.server_id = server_id
        self.owner_id = owner_id
        self.owner_generation = owner_generation
        self.activation = activation

    def connect_session(self, *, transport_options=None, **kwargs):
        options = transport_options or TransportOptions()
        server_id, owner_id = self.server_id, self.owner_id
        owner_generation = self.owner_generation

        personal, available = self.personal, self.available

        class MemberSession(options.session_class):
            async def send_request(self, request, *args, **kwargs):
                if available and not available():
                    raise RuntimeError("The group member is no longer running at this endpoint.")
                if personal:
                    authorize_member(get_http_request(), server_id, owner_generation)
                send = super().send_request(request, *args, **kwargs)
                if isinstance(request, types.CallToolRequest):
                    try:
                        verification = get_http_request().scope.get(VERIFICATION_GUARD)
                    except RuntimeError:
                        verification = None
                    return await observe(
                        server_id, owner_id, request.params.name,
                        "verification" if verification else "group", send,
                        owner_generation=owner_generation,
                        deadline=verification.deadline if verification else None,
                    )
                return await send

        return self.transport.connect_session(
            transport_options=replace(options, session_class=MemberSession), **kwargs
        )

    def get_session_id(self):
        return self.transport.get_session_id()

    async def close(self):
        await self.transport.close()
