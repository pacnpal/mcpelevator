"""Resolve group Skills and chart references against their live publishing member."""

import base64
import hmac
import json
import logging
import secrets
from dataclasses import dataclass, field

import httpx2
from fastapi import HTTPException
from fastmcp.exceptions import NotFoundError
from fastmcp.resources import ResourceContent, ResourceResult
from fastmcp.resources.base import InputRequiredResourceResult
from fastmcp.server.dependencies import get_http_request
from fastmcp.server.extensions import MethodBinding, ServerExtension
from fastmcp.server.middleware import Middleware
from fastmcp.server.providers.proxy import (
    ProxyClient,
    _relay_read_resource,
    _stash_proxy_request_context,
)
from fastmcp.skills.models import (
    GetSkillParams,
    GetSkillResult,
    ListSkillsParams,
    ListSkillsResult,
)
from mcp.shared.exceptions import MCPError
from mcp.types import InputRequiredResult, ResourceLink, TextContent, TextResourceContents
from mcp_types import INVALID_PARAMS

from app.api.tool_artifacts import ARTIFACT_META, _uri
from app.auth.cf_access import HEADER as CF_ASSERTION
from app.bridge.skills import SKILLS, VERSIONS, negotiated_settings

# A dot cannot occur in a member slug. These authorities cannot shadow a
# resource that FastMCP already namespaced with a member's slug.
_SKILL = "mcpe-content://group.content/"
_LINK = "mcpe-link://group.content/"
_VIEW = "ui://group.content/"
_PUBLICATION_CITATION = "mcpelevator.io/publication-citation"
logger = logging.getLogger(__name__)


async def visible_skills(client):
    if negotiated_settings(client) is None:
        return []
    return await client.list_skills(cache_mode="bypass")


def reference(member, uri):
    return f"{_SKILL}{member}/{uri}"


def origin(uri):
    member, _, original = uri.removeprefix(_SKILL).partition("/")
    return member, original


def scoped_skill(member, entry):
    resources = entry.resources
    if resources != "dynamic":
        resources = [
            file.model_copy(update={"uri": reference(member, file.uri)})
            for file in resources
        ]
    return entry.model_copy(
        update={"uri": reference(member, entry.uri), "resources": resources}
    )


@dataclass(frozen=True)
class ContentMember:
    upstream: ProxyClient
    address: str
    process: object
    owner_generation: int
    activation: str = field(default_factory=lambda: secrets.token_hex(16))


class GroupSkills(ServerExtension):
    identifier = SKILLS

    def __init__(self, live_process):
        self.live_process = live_process
        self.members: dict[str, ContentMember] = {}
        self.link_key = secrets.token_bytes(32)

    def bind(self, member, address, upstream, generation, process):
        """Keep issued grants across group changes while their publisher is still mounted."""
        previous = self.members.get(member)
        if (
            previous
            and previous.process is process
            and previous.address == address
            and previous.upstream.transport.personal == upstream.transport.personal
            and previous.owner_generation == generation
        ):
            return previous
        return ContentMember(upstream, address, process, generation)

    def current(self, member):
        mounted = self.members.get(member)
        if mounted is None or mounted.process is not self.live_process(member):
            raise NotFoundError("Group member unavailable")
        return mounted

    def chart_reference(self, member, uri, activation):
        headers = get_http_request().headers
        binding = json.dumps(
            [
                member,
                uri,
                activation,
                headers.get("authorization"),
                headers.get(CF_ASSERTION),
            ]
        ).encode()
        signature = hmac.digest(self.link_key, binding, "sha256").hex()
        prefix = _VIEW if uri.startswith("ui://") else _LINK
        return f"{prefix}{member}/{signature}/{uri}"

    def project_member_result(self, transport, result):
        mounted = self.current(transport.server_id)
        if mounted.activation != transport.activation:
            raise NotFoundError("Group member unavailable")
        links = MemberLinks(self, transport.server_id, mounted.activation)
        return links.project_result(result)

    def methods(self):
        return [
            MethodBinding("skills/list", ListSkillsParams, self.list_page, VERSIONS),
            MethodBinding("skills/get", GetSkillParams, self.get_entry, VERSIONS),
        ]

    async def get_entry(self, context, params):
        member, _ = origin(params.uri)
        mounted = self.members.get(member)
        if params.uri.startswith(_SKILL) and mounted is not None:
            async with mounted.upstream.new() as client:
                for entry in await visible_skills(client):
                    if reference(member, entry.uri) == params.uri:
                        return GetSkillResult(
                            skill=scoped_skill(member, entry),
                            ttl_ms=0,
                            cache_scope="private",
                        )
        raise MCPError(code=INVALID_PARAMS, message="Group skill unavailable")

    async def list_page(self, context, params):
        skills = []
        for member, mounted in self.members.items():
            try:
                async with mounted.upstream.new() as client:
                    entries = await visible_skills(client)
                    skills.extend(scoped_skill(member, entry) for entry in entries)
            except (MCPError, HTTPException, httpx2.HTTPError, OSError, RuntimeError, ValueError):
                # A member can stop between reconciles. Other publishers still serve.
                logger.warning("Skills unavailable on member %s", member)
        return ListSkillsResult(skills=skills, ttl_ms=0, cache_scope="private")


class MemberLinks(Middleware):
    def __init__(self, skills, member, activation):
        self.skills = skills
        self.member = member
        self.activation = activation

    def link(self, uri):
        return self.skills.chart_reference(self.member, str(uri), self.activation)

    async def on_list_tools(self, context, call_next):
        tools = await call_next(context)
        result = []
        for tool in tools:
            ui = (tool.meta or {}).get("ui")
            if (
                isinstance(ui, dict)
                and isinstance(uri := ui.get("resourceUri"), str)
                and uri.startswith("ui://")
            ):
                ui = {**ui, "resourceUri": self.link(uri)}
                tool = tool.model_copy(update={"meta": {**tool.meta, "ui": ui}})
            result.append(tool)
        return result

    def resource_link(self, item):
        meta = item.meta
        declared = (meta or {}).get(ARTIFACT_META)
        if isinstance(declared, dict):
            targets = {
                key: self.link(uri)
                for key in ("versionedUri", "currentUri")
                if (uri := _uri(declared.get(key))) is not None
            }
            meta = {**meta, ARTIFACT_META: {**declared, **targets}}
        return item.model_copy(update={"uri": self.link(item.uri), "meta": meta})

    async def on_call_tool(self, context, call_next):
        return self.project_result(await call_next(context))

    def project_result(self, result):
        if not any(isinstance(item, ResourceLink) for item in result.content):
            return result
        content = []
        citations = {}
        for item in result.content:
            if isinstance(item, ResourceLink):
                link = self.resource_link(item)
                if (item.meta or {}).get(_PUBLICATION_CITATION) is True:
                    original, scoped = str(item.uri), str(link.uri)
                    citations[original] = scoped
                    if item.name == original:
                        link = link.model_copy(update={"name": scoped})
                item = link
            content.append(item)
        if citations:
            for index, item in enumerate(content):
                if isinstance(item, TextContent):
                    citation, newline, original = item.text.rpartition("\n")
                    if newline and (scoped := citations.get(original)):
                        content[index] = item.model_copy(update={"text": f"{citation}\n{scoped}"})
        return result.model_copy(update={"content": content})


class ContentReads(Middleware):
    def __init__(self, skills):
        self.skills = skills

    async def on_read_resource(self, context, call_next):
        uri = str(context.message.uri)
        if uri.startswith((_LINK, _VIEW)):
            member, _, rest = uri.removeprefix(_LINK).removeprefix(_VIEW).partition("/")
            _, _, original = rest.partition("/")
            is_link = True
        elif uri.startswith(_SKILL):
            member, original = origin(uri)
            is_link = False
        else:
            return await call_next(context)
        mounted = self.skills.current(member)
        if is_link and not hmac.compare_digest(
            uri.encode(),
            self.skills.chart_reference(member, original, mounted.activation).encode(),
        ):
            raise NotFoundError("Group resource unavailable")
        async with mounted.upstream.new() as client:
            if not is_link:
                entries = await visible_skills(client)
                if not any(
                    original == entry.uri
                    or (
                        entry.resources != "dynamic"
                        and any(file.uri == original for file in entry.resources)
                    )
                    for entry in entries
                ):
                    raise NotFoundError("Group resource unavailable")
            if self.skills.current(member) is not mounted:
                raise NotFoundError("Group member unavailable")
            ctx = context.fastmcp_context
            _stash_proxy_request_context(client, ctx)
            result = await _relay_read_resource(client, original, ctx)
            if self.skills.current(member) is not mounted:
                raise NotFoundError("Group member unavailable")
            if isinstance(result, InputRequiredResult):
                return InputRequiredResourceResult(result)
            blocks = result.contents
            if blocks and all(str(block.uri) == original for block in blocks):
                return ResourceResult(
                    [
                        ResourceContent(
                            block.text
                            if isinstance(block, TextResourceContents)
                            else base64.b64decode(block.blob, validate=True),
                            block.mime_type,
                            block.meta,
                        )
                        for block in blocks
                    ]
                )
        raise NotFoundError("Group resource unavailable")
