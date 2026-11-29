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
    ListResourcesResult,
    PaginatedRequestParams,
    Request,
    Resource,
)
from mcp_types.version import MODERN_PROTOCOL_VERSIONS

from app.bridge.tasks import TASKS

SKILLS = "io.modelcontextprotocol/skills"
VERSIONS = frozenset(MODERN_PROTOCOL_VERSIONS)


class _SkillNegotiation:
    """Use the SDK's revision fallback and retry policy with a Skills-only modern leg."""

    def __init__(self, session, remote_tools):
        self.session = session
        self.remote_tools = remote_tools
        self.adopt = session.adopt
        self.initialize = session.initialize
        self.tried_handshake = False

    async def send_discover(self, version):
        result = await self.session.send_discover(version)
        capabilities = result.get("capabilities") or {}
        extensions = capabilities.get("extensions") or {}
        if capabilities.get("resources") is not None and SKILLS in extensions and not (
            self.remote_tools and TASKS in extensions
        ):
            return result
        # The SDK falls back to initialize for a rejected probe. This preserves
        # roots, sampling and elicitation for dual-era ordinary Servers. If a
        # modern-only peer rejects that initialize, its corrective probe wins.
        if self.tried_handshake:
            return result
        self.tried_handshake = True
        raise MCPError(
            code=METHOD_NOT_FOUND, message="Prefer handshake for this operation"
        )


async def negotiate_direct(session, *, remote_tools=False):
    async with _conformant_discover_only(session):
        await negotiate_auto(_SkillNegotiation(session, remote_tools))


def negotiated_settings(client):
    caps = client.server_capabilities
    if client.protocol_version in VERSIONS and caps and caps.resources is not None:
        return (caps.extensions or {}).get(SKILLS)
    return None


class SkillDiscovery(Middleware):
    def __init__(self, client):
        self.client = client

    async def on_discover(self, context, call_next):
        result = await call_next(context)
        async with self.client.new() as client:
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
            async with self.client.new() as client:
                if negotiated_settings(client) is None:
                    raise
            uri = str(context.message.uri)
            resource = ProxyResource.from_mcp_resource(
                self.client.new, Resource(uri=uri, name=uri)
            )
            return await resource.read()


class DirectoryParams(PaginatedRequestParams):
    uri: str


class DirectSkills(ServerExtension):
    identifier = SKILLS

    def __init__(self, client):
        self.client = client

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
        async with self.client.new() as client:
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
