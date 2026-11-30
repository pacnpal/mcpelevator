"""Relay negotiated SEP-2663 jobs to their publishing Streamable HTTP Server."""

from __future__ import annotations

import hashlib
import json
import secrets
from copy import copy
from dataclasses import dataclass
from typing import Literal

from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.exceptions import ToolError
from fastmcp.server.dependencies import _is_client_tool_call, extract_version_spec
from fastmcp.server.extensions import MethodBinding, ServerExtension
from fastmcp.server.providers.fastmcp_provider import FastMCPProviderTool
from fastmcp.server.providers.proxy import (
    ProxyTool,
    _forwardable_request_meta,
    _forwardable_server_meta,
    default_proxy_elicitation_handler,
    default_proxy_log_handler,
    default_proxy_sampling_handler,
)
from fastmcp.utilities.versions import VersionSpec
from mcp.client._input_required import run_input_required_driver
from mcp.client.extension import advertise
from mcp.server.request_state import InvalidRequestState, RequestStateSecurity
from mcp.shared.exceptions import MCPError
from mcp.shared.inbound import MCP_NAME_HEADER, decode_header_value, x_mcp_header_map
from mcp.types import (
    INVALID_PARAMS,
    CallToolRequest,
    CallToolRequestParams,
    CallToolResult,
    ClientCapabilities,
    ElicitationCapability,
    InputRequiredResult,
    Request,
    RequestParams,
    RootsCapability,
    SamplingCapability,
)
from mcp_types.jsonrpc import HEADER_MISMATCH, MISSING_REQUIRED_CLIENT_CAPABILITY
from mcp_types.version import MODERN_PROTOCOL_VERSIONS
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from app.account_setup.access import OWNER_SCOPE
from app.outcomes.member import MemberTransport

TASKS = "io.modelcontextprotocol/tasks"
_WIRE = TypeAdapter(dict)


def credential_scope(ctx):
    request = ctx.request
    if request is None:
        return None
    # These are the credentials the outer /s and /g chokepoints recognize.
    credentials = [request.headers.get(k) for k in ("authorization", "cf-access-jwt-assertion")]
    if binding := request.headers.get("x-mcpe-session-binding"):
        credentials.append(binding)
    if owner_hash := request.scope.get(OWNER_SCOPE):
        credentials.append(owner_hash)
    if any(credentials):
        return hashlib.sha256(json.dumps(credentials).encode()).hexdigest()
    return None


def request_state_security():
    return RequestStateSecurity(keys=[secrets.token_bytes(32)], bind_principal=credential_scope)


class _WireResult(BaseModel):
    model_config = ConfigDict(extra="allow")


class _CreatedTask(_WireResult):
    result_type: Literal["task"] = Field(alias="resultType")
    task_id: str = Field(alias="taskId")


_SUBMISSION = TypeAdapter(_CreatedTask | CallToolResult | InputRequiredResult)


class _TaskParams(RequestParams):
    task_id: str


class _UpdateParams(_TaskParams):
    input_responses: dict


class _TaskRequest(Request[dict, str]):
    name_param = "taskId"


def _supports_tasks(client):
    capabilities = client.server_capabilities
    return (
        client.protocol_version in MODERN_PROTOCOL_VERSIONS
        and capabilities is not None
        and TASKS in (capabilities.extensions or {})
    )


def _unavailable():
    return MCPError(code=INVALID_PARAMS, message="Task lost or unavailable")


@dataclass
class _Target:
    client: Client
    url: str
    name: str
    member: str | None
    parameters: dict
    task_support: str | None

    @property
    def identity(self) -> list[str | int | None]:
        identity: list[str | int | None] = [self.member, self.url, self.name]
        if isinstance(self.client.transport, MemberTransport):
            # Restarts and owner transfers can both reuse the same bridge address.
            transport = self.client.transport
            return [*identity, transport.owner_generation, transport.activation]
        return identity


class TaskRelay(ServerExtension):
    """Keep the publisher's job id in a sealed, route-local handle.

    The publisher stores task state. Each follow-up resolves the exposed tool
    again so a hidden tool, removed member or different bridge cannot redeem
    the handle. A new relay instance has a new key and reports old jobs lost.
    """
    identifier = TASKS

    def __init__(self, current_turn, *, project_member_result=None):
        self.current_turn = current_turn
        self.project_member_result = project_member_result
        self.codec = RequestStateSecurity.ephemeral().codec

    async def _target(self, exposed: str, version: str | None) -> _Target | None:
        # FastMCP applies tool visibility, aliases and namespaces before returning
        # the component. Follow that component to its configured publishing transport.
        revision = VersionSpec(eq=version) if version else None
        tool = await self.server.get_tool(exposed, revision)
        if isinstance(tool, FastMCPProviderTool):
            tool = await tool._server.get_tool(tool._original_name, revision)
        if not isinstance(tool, ProxyTool):
            return None
        client = await tool._get_client()
        transport = client.transport
        endpoint = transport.transport if isinstance(transport, MemberTransport) else transport
        if not isinstance(endpoint, StreamableHttpTransport):
            return None
        if client._transport_options and client._transport_options.forward_incoming_headers:
            return None  # the built-in control Server uses a separate authorization path
        return _Target(
            client,
            endpoint.url,
            tool._backend_name or tool.name,
            getattr(client, "member", None),
            tool.parameters,
            tool.execution.task_support if tool.execution else None,
        )

    def methods(self):
        return [
            MethodBinding("tasks/get", _TaskParams, self._follow, MODERN_PROTOCOL_VERSIONS),
            MethodBinding("tasks/cancel", _TaskParams, self._follow, MODERN_PROTOCOL_VERSIONS),
            MethodBinding("tasks/update", _UpdateParams, self._follow, MODERN_PROTOCOL_VERSIONS),
        ]

    def _check_follow(self, ctx, params):
        if self.client_settings(ctx) is None:
            raise MCPError(
                code=MISSING_REQUIRED_CLIENT_CAPABILITY,
                message="Tasks capability required",
                data={"requiredCapabilities": {"extensions": {TASKS: {}}}},
            )
        if ctx.request is not None:
            name = ctx.request.headers.get(MCP_NAME_HEADER)
            if name is None or decode_header_value(name) != params.task_id:
                raise MCPError(code=HEADER_MISMATCH, message="Mcp-Name must match taskId")

    async def _follow(self, ctx, params):
        self._check_follow(ctx, params)
        try:
            owner, exposed, version, identity, job = json.loads(self.codec.unseal(params.task_id))
        except InvalidRequestState:
            raise _unavailable() from None
        if owner != credential_scope(ctx):
            raise _unavailable()
        target = await self._target(exposed, version)
        if target is None or target.identity != identity:
            raise _unavailable()
        async with Client(target.client.transport, extensions=[advertise(TASKS)]) as upstream:
            if not _supports_tasks(upstream):
                raise _unavailable()
            outgoing = {"taskId": job}
            if isinstance(params, _UpdateParams):
                outgoing["inputResponses"] = params.input_responses
            try:
                result = await upstream.session.send_request(
                    _TaskRequest(method=ctx.method, params=outgoing),
                    _WIRE,
                )
            except MCPError as exc:
                # The upstream may include its private task id in a not-found error.
                if exc.error.code == INVALID_PARAMS and ctx.method == "tasks/get":
                    raise _unavailable() from None
                raise MCPError(
                    code=exc.error.code, message="Upstream task request failed"
                ) from None
        if ctx.method != "tasks/get":
            return _WireResult(resultType="complete")
        if result.get("taskId") != job:
            raise _unavailable()
        if self.project_member_result is not None and result.get("status") == "completed":
            completed = CallToolResult.model_validate(result["result"])
            projected = self.project_member_result(target.client.transport, completed)
            if projected is not completed:
                result["result"] = projected.model_dump(
                    mode="json", by_alias=True, exclude_unset=True
                )
        result["taskId"] = params.task_id
        return _WireResult.model_validate(result)

    async def intercept_tool_call(self, params, context, call_next):
        rc = context.request_context
        if (
            not _is_client_tool_call()
            or rc is None
            or rc.protocol_version not in MODERN_PROTOCOL_VERSIONS
            or context.client_extension_settings(TASKS) is None
        ):
            return await call_next()
        version = extract_version_spec(params.meta)
        target = await self._target(params.name, version)
        if target is None:
            return await call_next()
        if target.member is None and target.task_support not in ("optional", "required"):
            # A group's member bridge makes this choice at the publisher. There, keep
            # ordinary tools on the handshake path if it can carry server requests.
            # Check this connection's session id separately from concurrent callers.
            probe = target.client.new()
            probe.transport = copy(target.client.transport)
            async with probe:
                has_back_channel = (
                    probe.protocol_version not in MODERN_PROTOCOL_VERSIONS
                    and probe.transport.get_session_id() is not None
                )
            if has_back_channel:
                return await call_next()
        has = rc.session.check_client_capability
        turn = self.current_turn()
        upstream = Client(
            target.client.transport,
            extensions=[advertise(TASKS)],
            log_handler=turn.log if turn is not None else default_proxy_log_handler,
            roots=[] if has(ClientCapabilities(roots=RootsCapability())) else None,
            elicitation_handler=default_proxy_elicitation_handler
            if has(ClientCapabilities(elicitation=ElicitationCapability()))
            else None,
            sampling_handler=default_proxy_sampling_handler
            if has(ClientCapabilities(sampling=SamplingCapability()))
            else None,
        )
        async with upstream:
            if _supports_tasks(upstream):
                result = await self._submit(upstream, target, params, context, turn)
            else:
                result = None
        if result is None:
            return await call_next()  # discovery alone reached the other Server
        result["_meta"] = _forwardable_server_meta(result.get("_meta")) or None
        if result.get("resultType") != "task":
            completed = CallToolResult.model_validate(result)
            if self.project_member_result is not None:
                return self.project_member_result(target.client.transport, completed)
            return completed
        binding = [credential_scope(rc), params.name, version, target.identity, result["taskId"]]
        result["taskId"] = self.codec.seal(json.dumps(binding).encode())
        return _WireResult.model_validate(result)

    async def _submit(self, upstream, target, params, context, turn):
        # Match ProxyTool.run's x-mcp-header mirroring on the fresh modern session.
        upstream.session._x_mcp_header_maps[target.name] = x_mcp_header_map(target.parameters)

        async def send(answers, state):
            call = CallToolRequestParams(
                name=target.name,
                arguments=params.arguments,
                _meta=_forwardable_request_meta(context),
                input_responses=answers,
                request_state=state,
            )
            result = await upstream.session.send_request(
                CallToolRequest(params=call),
                _SUBMISSION,
                progress_callback=turn.progress if turn is not None else context.report_progress,
            )
            if isinstance(result, InputRequiredResult):
                return result
            return result.model_dump(by_alias=True, exclude_unset=True)

        first = await send(None, None)
        if not isinstance(first, InputRequiredResult):
            return first
        # A publisher can ask for ordinary foreground input before issuing a task.
        # Keep the original proxied request alive across those legs. The SDK owns
        # round limits, state-only backoff, refusal and concurrent input dispatch.
        if turn is None:
            raise ToolError("Interactive task submission is unavailable")
        return await run_input_required_driver(
            first,
            dispatch=lambda key, question: turn.ask(question),
            retry=send,
        )
