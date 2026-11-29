"""Observe the member session that actually receives a group tools/call."""

from dataclasses import replace

from fastmcp.client.transports import ClientTransport
from fastmcp.client.transports.base import TransportOptions
from mcp import types

from app.outcomes.calls import observe


class MemberTransport(ClientTransport):
    def __init__(self, transport, server_id, owner_id, owner_generation):
        self.transport = transport
        self.legacy_only = transport.legacy_only
        self.server_id = server_id
        self.owner_id = owner_id
        self.owner_generation = owner_generation

    def connect_session(self, *, transport_options=None, **kwargs):
        options = transport_options or TransportOptions()
        server_id, owner_id = self.server_id, self.owner_id
        owner_generation = self.owner_generation

        class MemberSession(options.session_class):
            async def send_request(self, request, *args, **kwargs):
                send = super().send_request(request, *args, **kwargs)
                if isinstance(request, types.CallToolRequest):
                    return await observe(
                        server_id, owner_id, request.params.name, "group", send,
                        owner_generation=owner_generation,
                    )
                return await send

        return self.transport.connect_session(
            transport_options=replace(options, session_class=MemberSession), **kwargs
        )

    def get_session_id(self):
        return self.transport.get_session_id()

    async def close(self):
        await self.transport.close()
