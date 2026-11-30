"""Scope an idempotency key at each authorized MCP boundary before forwarding it."""

import hashlib
import hmac
import json
import secrets
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from fastmcp.exceptions import NotFoundError, PromptError, ResourceError, ToolError
from fastmcp.prompts import Message, PromptResult
from fastmcp.prompts.base import InputRequiredPromptResult
from fastmcp.resources import ResourceContent, ResourceResult
from fastmcp.resources.base import InputRequiredResourceResult
from fastmcp.server.dependencies import _is_client_tool_call, fastmcp_request_ctx
from fastmcp.server.middleware import Middleware
from fastmcp.tools import ToolResult
from fastmcp.tools.base import InputRequiredToolResult
from mcp.server.request_state import InvalidRequestState
from mcp.types import (
    CallToolResult,
    ClientCapabilities,
    ElicitationCapability,
    ElicitRequest,
    ElicitResult,
    InputRequiredResult,
)
from mcp_types.version import MODERN_PROTOCOL_VERSIONS

from app.bridge.tasks import TASKS, TaskRelay, _WireResult, _unavailable, credential_scope
from app.config import get_settings
from app.plugins.comparison_input import units_form
from app.plugins.comparison_jobs import MARKER
from app.util import secret_file


class ComparisonScope(Middleware):
    def __init__(self, server, route, enabled_for=None):
        self.server = server
        self.route = route
        self.enabled_for = enabled_for

    async def on_call_tool(self, context, call_next):
        message = context.message
        args = message.arguments or {}
        key = args.get("request_id")
        if (
            isinstance(key, str)
            and 0 < len(key) <= 128
            and (self.enabled_for is None or self.enabled_for(message.name))
        ):
            tool = await self.server.get_tool(message.name)
            if tool and (tool.meta or {}).get(MARKER):
                secret = secret_file(
                    get_settings().data_dir / "comparison-scope.key",
                    lambda: secrets.token_bytes(32),
                    lambda data: len(data) == 32,
                )
                rc = context.fastmcp_context.request_context
                if rc is None or rc.request is None:
                    raise ToolError("A comparison job requires an MCP request")
                principal = credential_scope(rc)
                binding = json.dumps([self.route, message.name, principal, key]).encode()
                private = hmac.new(secret, binding, hashlib.sha256).hexdigest()
                message = message.model_copy(update={"arguments": {**args, "request_id": private}})
                context = context.copy(message=message)
        return await call_next(context)


class PublicationReviews(Middleware):
    """Deliver a modern publisher's units form on a handshake caller's backchannel."""

    def __init__(self, server, disabled):
        self.server = server
        self.disabled = disabled

    async def on_discover(self, context, call_next):
        result = await call_next(context)
        if not any((tool.meta or {}).get(MARKER) for tool in await self.server.list_tools()):
            extensions = dict(result.capabilities.extensions or {})
            extensions.pop(TASKS, None)
            result.capabilities.extensions = extensions
        return result

    async def on_call_tool(self, context, call_next):
        """Deliver the publisher's ordinary question if this caller negotiated forms."""
        ctx = context.fastmcp_context
        msg = context.message
        args = msg.arguments or {}
        if (
            args.get("request_id") is not None
            or args.get("units") is not None
            or ctx.request_context is None
            or not ctx.session.check_client_capability(
                ClientCapabilities(elicitation=ElicitationCapability())
            )
        ):
            return await call_next(context)

        tool = await self.server.get_tool(msg.name)
        if not tool or not (tool.meta or {}).get(MARKER):
            return await call_next(context)

        def answered(pin, reply):
            if reply.action != "accept":
                return ToolResult(content=reply.action)
            units = (reply.content or {}).get("units")
            if units not in ("ms", "s"):
                raise ToolError("Choose ms or s")
            return context.copy(
                message=msg.model_copy(
                    update={
                        "arguments": {**args, "answer_for": pin, "units": units},
                    }
                )
            )

        state = ctx.request_state
        if state and state.startswith("published-units/"):
            reply = (ctx.input_responses or {}).get("units")
            if not isinstance(reply, ElicitResult):
                raise ToolError("Missing comparison answer")
            follow = answered(state.removeprefix("published-units/"), reply)
        else:
            result = await call_next(context)
            data = result.structured_content or {}
            if data.get("required") != "units" or not data.get("answer_for"):
                return result
            form = units_form(result.content[0].text, data["choices"])
            if ctx.request_context.protocol_version in MODERN_PROTOCOL_VERSIONS:
                return InputRequiredToolResult(
                    InputRequiredResult(
                        request_state="published-units/" + data["answer_for"],
                        input_requests={"units": ElicitRequest(params=form)},
                    )
                )
            from app.plugins.notebook_comparison import ask_units

            reply = await ask_units(ctx, form.message, data["choices"])
            if reply is None:
                return result
            follow = answered(data["answer_for"], reply)
        if isinstance(follow, ToolResult):
            return follow
        if not state:
            return await call_next(follow)
        # This state was issued by this bridge. The publisher expects an
        # ordinary, revision-pinned answer and verifies its own wire tokens.
        rc = ctx.request_context
        params = {
            k: v for k, v in rc._srctx.params.items() if k not in ("requestState", "inputResponses")
        }
        token = fastmcp_request_ctx.set(replace(rc, _srctx=replace(rc._srctx, params=params)))
        try:
            return await call_next(follow)
        finally:
            fastmcp_request_ctx.reset(token)

    async def on_request(self, context, call_next):
        if self.disabled:
            if context.method == "prompts/get":
                component = await self.server.get_prompt(context.message.name)
                if component and (component.meta or {}).get(MARKER):
                    raise PromptError("Comparison unavailable")
            elif context.method == "resources/read" and str(context.message.uri).endswith(
                "/review"
            ):
                component = await self.server.get_resource_template(str(context.message.uri))
                if component and (component.meta or {}).get(MARKER):
                    raise ResourceError("Comparison unavailable")
        result = await call_next(context)
        if not isinstance(result, (InputRequiredResourceResult, InputRequiredPromptResult)):
            return result
        ctx = context.fastmcp_context
        if ctx.request_context.protocol_version in MODERN_PROTOCOL_VERSIONS:
            return result
        ask = result.input_required
        form = ask.input_requests.get("units")
        if form is None or form.method != "elicitation/create":
            return result
        is_resource = isinstance(result, InputRequiredResourceResult)
        error = ResourceError if is_resource else PromptError
        reply = await ctx.session.elicit_form(
            message=form.params.message,
            requested_schema=form.params.requested_schema,
            related_request_id=ctx.request_id,
        )
        if reply.action != "accept":
            raise error(reply.action)
        follow = dict(input_responses={"units": reply}, request_state=ask.request_state)
        async with self.server.client_factory() as upstream:
            if is_resource:
                raw = await upstream.session.read_resource(str(context.message.uri), **follow)
                return ResourceResult(
                    [ResourceContent(block.text, block.mime_type) for block in raw.contents]
                )
            raw = await upstream.session.get_prompt(
                context.message.name, context.message.arguments, **follow
            )
            return PromptResult([Message(content=m.content, role=m.role) for m in raw.messages])


class PublishedTasks(TaskRelay):
    """Expose the publisher's ordinary job receipt through the stock Tasks protocol."""

    async def intercept_tool_call(self, params, context, call_next):
        args = params.arguments or {}
        rc = context.request_context
        if (
            not _is_client_tool_call()
            or args.get("request_id") is None
            or "job_action" in args
            or rc is None
            or rc.protocol_version not in MODERN_PROTOCOL_VERSIONS
            or context.client_extension_settings(TASKS) is None
        ):
            return await call_next()
        tool = await self.server.get_tool(params.name)
        if not tool or not (tool.meta or {}).get(MARKER):
            return await call_next()
        result = await call_next()
        data = result.structured_content
        if result.is_error or not data:
            return result
        original = rc._srctx.params["arguments"]["request_id"]
        binding = [
            credential_scope(rc),
            params.name,
            original,
            data["publication_revision"],
            data["revision"],
            data["created_at"],
        ]
        handle = self.codec.seal(json.dumps(binding).encode())
        return self._state(handle, data, create=True)

    @staticmethod
    def _state(handle, data, *, create=False):
        status = data["status"]
        return _WireResult(
            taskId=handle,
            resultType="task" if create else "complete",
            status="cancelled" if status == "declined" else status,
            createdAt=data["created_at"],
            lastUpdatedAt=data["updated_at"],
            ttlMs=86_400_000,
            pollIntervalMs=250,
        )

    async def _follow(self, ctx, params):
        self._check_follow(ctx, params)
        try:
            owner, tool, key, publication, revision, issued = json.loads(
                self.codec.unseal(params.task_id)
            )
        except InvalidRequestState:
            raise _unavailable() from None
        if owner != credential_scope(ctx) or datetime.now(timezone.utc) >= datetime.fromisoformat(
            issued
        ) + timedelta(days=1):
            raise _unavailable()
        args = {
            "request_id": key,
            "answer_for": f"{publication}.{revision}",
            "job_action": "status",
        }
        if ctx.method == "tasks/cancel":
            args["job_action"] = "cancel"
        elif ctx.method == "tasks/update" and "units" in params.input_responses:
            reply = ElicitResult.model_validate(params.input_responses["units"])
            if reply.action == "accept":
                args.update(job_action="answer", units=(reply.content or {}).get("units"))
            else:
                args["job_action"] = reply.action
        try:
            exposed = await self.server.get_tool(tool)
            if not exposed or not (exposed.meta or {}).get(MARKER):
                raise _unavailable()
            result = await self.server.call_tool(tool, args)
        except (ToolError, NotFoundError):
            raise _unavailable() from None
        if result.is_error or not result.structured_content:
            raise _unavailable()
        data = result.structured_content
        if (data["publication_revision"], data["revision"]) != (publication, revision):
            raise _unavailable()
        if ctx.method != "tasks/get":
            return _WireResult(resultType="complete")
        state = self._state(params.task_id, data)
        if data["status"] == "input_required":
            message = f"{data['lab']} {data['notebook']}: choose units (ms or s)."
            state.inputRequests = {
                "units": ElicitRequest(params=units_form(message, data["choices"])).model_dump(
                    mode="json", by_alias=True, exclude_none=True
                )
            }
        elif data["status"] == "completed":
            state.result = CallToolResult(
                content=result.content, structured_content=data
            ).model_dump(mode="json", by_alias=True, exclude_none=True)
        elif data["status"] == "failed":
            state.error = {"code": -32603, "message": "Comparison failed"}
        return state
