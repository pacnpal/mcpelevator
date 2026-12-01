"""Direct, single-origin Skills extension. Each caller gets upstream page boundaries."""

from contextlib import asynccontextmanager

from fastmcp.client.client import _conformant_discover_only
from fastmcp.exceptions import DisabledError, NotFoundError
from fastmcp.server.extensions import MethodBinding, ServerExtension
from fastmcp.server.middleware import Middleware
from fastmcp.server.providers.proxy import ProxyResource
from fastmcp.skills.models import GetSkillParams, ListSkillsParams
from mcp.client._probe import negotiate_auto
from mcp.shared.exceptions import MCPError
from mcp_types import (
    METHOD_NOT_FOUND,
    UNSUPPORTED_PROTOCOL_VERSION,
    DiscoverResult,
    ListResourcesResult,
    PaginatedRequestParams,
    Request,
    Resource,
)
from mcp_types.jsonrpc import HEADER_MISMATCH
from mcp_types.version import MODERN_PROTOCOL_VERSIONS

from app.bridge.tasks import TASKS

SKILLS = "io.modelcontextprotocol/skills"
VERSIONS = frozenset(MODERN_PROTOCOL_VERSIONS)


class _SkillNegotiation:
    """Keep SDK revision fallback while selecting the upstream mode for this operation."""

    def __init__(self, session, prefer_handshake, remote_tools):
        self.session = session
        self.prefer_handshake = prefer_handshake
        self.remote_tools = remote_tools
        self.adopt = session.adopt
        self.modern_offer = None

    async def initialize(self):
        try:
            await self.session.initialize()
        except MCPError as exc:
            # Some modern-only HTTP peers reject an unversioned initialize as
            # a header mismatch. Keep the conformant offer on this connection.
            if self.modern_offer is None or exc.code not in (HEADER_MISMATCH, METHOD_NOT_FOUND):
                raise
            self.session.adopt(self.modern_offer)

    async def send_discover(self, version):
        result = await self.session.send_discover(version)
        capabilities = result.get("capabilities") or {}
        extensions = capabilities.get("extensions") or {}
        skills = capabilities.get("resources") is not None and SKILLS in extensions
        task_metadata = self.remote_tools and TASKS in extensions
        if not task_metadata and (skills or not self.prefer_handshake):
            return result
        # The SDK falls back to initialize for a rejected probe. This preserves
        # roots, sampling and elicitation for dual-era ordinary Servers. If a
        # modern-only peer rejects that initialize, its corrective probe wins.
        if self.modern_offer is not None or not VERSIONS.intersection(result["supportedVersions"]):
            return result
        self.modern_offer = DiscoverResult.model_validate(result)
        raise MCPError(
            code=METHOD_NOT_FOUND, message="Prefer handshake for this operation"
        )


async def negotiate_direct(session, *, prefer_handshake, remote_tools, handshake_first):
    policy = session
    if handshake_first:
        # A successful discover pins a stateful SDK peer to the modern protocol.
        # A legacy caller needs its handshake metadata on this per-request connection.
        try:
            await session.initialize()
            return
        except MCPError as exc:
            if exc.code not in (HEADER_MISMATCH, METHOD_NOT_FOUND, UNSUPPORTED_PROTOCOL_VERSION):
                raise
    else:
        policy = _SkillNegotiation(session, prefer_handshake, remote_tools)
    async with _conformant_discover_only(session):
        await negotiate_auto(policy)


def negotiated_settings(client):
    caps = client.server_capabilities
    if client.protocol_version in VERSIONS and caps and caps.resources is not None:
        return (caps.extensions or {}).get(SKILLS)
    return None


class SkillDiscovery(Middleware):
    def __init__(self, client_factory):
        self.client_factory = client_factory

    async def on_discover(self, context, call_next):
        result = await call_next(context)
        async with self.client_factory() as client:
            settings = negotiated_settings(client)
        extensions = dict(result.capabilities.extensions or {})
        if settings is None:
            extensions.pop(SKILLS, None)
        else:
            extensions[SKILLS] = (
                {"directoryRead": True} if settings.get("directoryRead") is True else {}
            )
        result.capabilities.extensions = extensions
        return result

    async def on_read_resource(self, context, call_next):
        try:
            return await call_next(context)
        except DisabledError:
            raise
        except NotFoundError:
            # Skills may publish files by URI without listing or templating them.
            async with self.client_factory() as client:
                if negotiated_settings(client) is None:
                    raise
            uri = str(context.message.uri)
            resource = ProxyResource.from_mcp_resource(
                self.client_factory, Resource(uri=uri, name=uri)
            )
            return await resource.read()


class DirectoryParams(PaginatedRequestParams):
    uri: str


class DirectSkills(ServerExtension):
    identifier = SKILLS

    def __init__(self, client_factory):
        self.client_factory = client_factory

    def methods(self):
        return [
            MethodBinding("skills/list", ListSkillsParams, self.list_page, VERSIONS),
            MethodBinding(
                "resources/directory/read", DirectoryParams, self.directory, VERSIONS
            ),
            MethodBinding("skills/get", GetSkillParams, self.get_entry, VERSIONS),
        ]

    @asynccontextmanager
    async def upstream(self):
        async with self.client_factory() as client:
            if negotiated_settings(client) is None:
                raise MCPError(code=METHOD_NOT_FOUND, message="Skills unavailable")
            yield client

    async def directory(self, context, params):
        async with self.upstream() as client:
            if negotiated_settings(client).get("directoryRead") is not True:
                raise MCPError(
                    code=METHOD_NOT_FOUND, message="Directory reads unavailable"
                )
            request = Request(
                method="resources/directory/read",
                params=DirectoryParams(uri=params.uri, cursor=params.cursor),
            )
            result = await client.session.send_request(request, ListResourcesResult)
            return result.model_copy(update={"cache_scope": "private"})

    async def get_entry(self, context, params):
        async with self.upstream() as client:
            result = await client.get_skill_mcp(params.uri, cache_mode="bypass")
            return result.model_copy(update={"cache_scope": "private"})

    async def list_page(self, context, params):
        async with self.upstream() as client:
            page = await client.list_skills_mcp(
                cursor=params.cursor, cache_mode="bypass"
            )
            return page.model_copy(update={"cache_scope": "private"})
