"""Local upload-only profile for the pinned experimental MCP Files WG draft."""

from __future__ import annotations

import asyncio
import secrets
from base64 import urlsafe_b64encode
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from io import BytesIO
from ipaddress import ip_address
from time import monotonic
from typing import Annotated, Literal
from zipfile import BadZipFile, ZipFile

from fastmcp.exceptions import ToolError
from fastmcp.server.dependencies import get_http_request
from fastmcp.server.extensions import ServerExtension
from fastmcp.server.middleware import Middleware
from mcp.server.request_state import RequestStateBoundary, RequestStateSecurity
from mcp.shared.exceptions import MCPError
from mcp.types import (
    CallToolResult,
    DiscoverResult,
    InputRequiredResult,
    ResourceLink,
    TextContent,
)
from mcp_types.jsonrpc import INVALID_PARAMS, MISSING_REQUIRED_CLIENT_CAPABILITY
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlmodel import Session
from starlette.requests import ClientDisconnect, Request
from starlette.responses import Response

from app.auth.principal import credential_principal
from app.db import get_engine, repo
from app.registry import service
from app.runners.builtin import PATH, is_internal

EXTENSION = "io.modelcontextprotocol/files"
_TARGET = "/uploads"
_TOOL = "inspect_selected_workbook"
_RECEIPTS = "mcpelevator://workbook-receipts"
_RECEIPT_TEMPLATE = f"{_RECEIPTS}/{{receipt}}"
_VERIFIED = "Verified one selected XLSX workbook."
_PROTOCOL = "2026-07-28"
_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_MAX_BYTES = 256 * 1024
_TTL_SECONDS = 60
_MAX_PENDING = 16
_TOKEN_HEADER = "X-MCPE-Upload-Token"
_RESOURCE_NOT_FOUND = -32002

Caller = tuple[str, str, str, str]


class _Digest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    algorithm: Literal["sha-256"]
    value: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$")


class _Workbook(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: str = Field(min_length=1, max_length=128)
    name: str = Field(default="", max_length=255)
    mime_type: Literal[_MIME] = Field(alias="mimeType")
    size: int = Field(gt=0, le=_MAX_BYTES)
    digest: _Digest


class _UploadRequired(BaseModel):
    result_type: Literal["upload_required"] = Field(default="upload_required", alias="resultType")
    uploads: list[dict]
    request_state: str = Field(alias="requestState")


@dataclass
class _Pending:
    caller: Caller
    arguments: dict
    file: _Workbook
    target: str | None
    expires: float
    download: bool
    data: bytes | None = None
    receiving: bool = False
    consumed: bool = False
    receipt: str | None = None


def _caller(request: Request) -> Caller | None:
    if not request.client or is_internal(request):
        return None
    if request.url.hostname not in ("127.0.0.1", "::1", "localhost"):
        return None
    try:
        if not ip_address(request.client.host).is_loopback:
            return None
    except ValueError:
        return None
    with Session(get_engine()) as session:
        principal = credential_principal(request, session, cloudflare=False)
        if principal is None or principal.user_id is None or principal.token_id is None:
            return None
        user = repo.get_user(session, principal.user_id)
        builtin = service.get_builtin(session)
        if user is None or not user.control_mcp or builtin is None or not builtin.enabled:
            return None
    return principal.user_id, principal.token_id, request.url.scheme, request.url.netloc


def _upload_settings(context) -> dict | None:
    rc = context.request_context if context is not None else None
    if rc is None or rc.protocol_version != _PROTOCOL:
        return None
    settings = context.client_extension_settings(EXTENSION)
    if (
        settings is None or "revision" in settings or not isinstance(settings.get("upload"), dict)
        or ("download" in settings and not isinstance(settings["download"], dict))
    ):
        return None
    return settings


def _token() -> str:
    return "mcpe_" + secrets.token_urlsafe(24)


def _tool_result(text: str, *, error: bool = False) -> CallToolResult:
    return CallToolResult(is_error=error, content=[TextContent(type="text", text=text)])


def _is_workbook(data: bytes) -> bool:
    # Inspect the central directory only. Never extract entries or evaluate workbook content.
    try:
        with ZipFile(BytesIO(data)) as archive:
            names = set(archive.namelist())
    except (BadZipFile, OSError):
        return False
    required = {"[Content_Types].xml", "_rels/.rels", "xl/workbook.xml"}
    return required <= names and any(name.startswith("xl/worksheets/") for name in names)


class WorkbookUpload(Middleware, ServerExtension):
    identifier = EXTENSION
    upload_path = PATH + _TARGET

    def __init__(self) -> None:
        self._pending: dict[str, _Pending] = {}
        self.security = RequestStateSecurity.ephemeral(audience="mcpelevator")
        # Keep the control endpoint's ordinary MRTR lifetime. Only workbook offers
        # are sealed with the shorter transfer lifetime, using the same codec.
        upload_security = RequestStateSecurity(
            codec=self.security.codec, ttl=_TTL_SECONDS, audience=self.security.audience,
        )
        self._state_boundary = RequestStateBoundary(upload_security, default_audience=None)

    def install(self, mcp) -> None:
        mcp.add_extension(self)
        mcp.add_middleware(self)

        @mcp.tool(name=_TOOL, annotations={"readOnlyHint": True, "openWorldHint": False})
        async def inspect_selected_workbook(
            workbook: Annotated[_Workbook, Field(json_schema_extra={
                "type": "object", "x-mcp-file": {"accept": [_MIME], "maxSize": _MAX_BYTES},
            })],
        ) -> str:
            """Inspect an explicitly selected workbook using the experimental upload profile."""
            raise ToolError("Selected workbook requires the experimental upload profile")

        @mcp.resource(_RECEIPT_TEMPLATE, mime_type="text/plain")
        async def workbook_receipt(receipt: str) -> str:
            """Read a workbook verification receipt without the Files extension."""
            return _VERIFIED

    async def on_list_resource_templates(self, context, call_next):
        # The tool result supplies the only usable receipt locators.
        return [
            template for template in await call_next(context)
            if template.uri_template != _RECEIPT_TEMPLATE
        ]

    async def check_resource_access(self, context) -> None:
        uri = str(context.message.uri)
        prefix = f"{_RECEIPTS}/"
        if not uri.startswith(prefix):
            return
        receipt = uri[len(prefix):]
        caller = _caller(get_http_request())
        if not any(
            item.receipt == receipt and item.caller == caller and monotonic() < item.expires
            for item in self._pending.values()
        ):
            raise MCPError(code=_RESOURCE_NOT_FOUND, message="Workbook receipt is unavailable")

    async def on_discover(self, context, call_next):
        result = await call_next(context)
        if not isinstance(result, DiscoverResult):
            return result
        extensions = dict(result.capabilities.extensions or {})
        extensions.pop(EXTENSION, None)
        if _upload_settings(context.fastmcp_context) is not None and _caller(get_http_request()):
            extensions[EXTENSION] = {"upload": {}}
        return result.model_copy(update={
            "capabilities": result.capabilities.model_copy(update={"extensions": extensions or None}),
        })

    async def on_list_tools(self, context, call_next):
        tools = await call_next(context)
        if _upload_settings(context.fastmcp_context) is not None and _caller(get_http_request()):
            return tools
        return [tool for tool in tools if tool.name != _TOOL]

    async def intercept_tool_call(self, params, context, call_next):
        if params.name != _TOOL:
            return await call_next()
        caller = _caller(get_http_request())
        if caller is None:
            raise ToolError("Selected workbook profile is unavailable")
        settings = _upload_settings(context)
        if settings is None:
            raise MCPError(
                code=MISSING_REQUIRED_CLIENT_CAPABILITY, message="Workbook upload capability required",
                data={"requiredCapabilities": {"extensions": {EXTENSION: {"upload": {}}}}},
            )
        args = params.arguments or {}
        download = "download" in settings
        if params.request_state is not None:
            return self._finish(params.request_state, caller, args, download)
        try:
            if set(args) != {"workbook"}:
                raise ToolError("Select one workbook")
            workbook = _Workbook.model_validate(args["workbook"])
        except ValidationError:
            raise ToolError("Select a non-empty XLSX workbook and provide its SHA-256 digest") from None
        if len(self._pending) >= _MAX_PENDING:
            raise ToolError("Workbook transfer capacity is full")

        state, target = _token(), _token()
        deadline = monotonic() + _TTL_SECONDS
        expires_at = datetime.now(UTC) + timedelta(seconds=_TTL_SECONDS)
        # FastMCP's incoming MRTR boundary expects SDK-sealed state. Reuse the
        # same boundary for this extension outcome, which the SDK does not yet know.
        async def sealable(_context):
            return InputRequiredResult(request_state=state)

        sealed = await self._state_boundary(context.request_context._srctx, sealable)
        self._pending[state] = _Pending(caller, args, workbook, target, deadline, download)
        asyncio.get_running_loop().call_later(deadline - monotonic(), self._pending.pop, state, None)
        return _UploadRequired(
            requestState=sealed.request_state,
            uploads=[{
                "fileId": workbook.id, "path": _TARGET, "method": "PUT", "credentials": "include",
                "headers": {"Content-Type": _MIME, _TOKEN_HEADER: target},
                "expiresAt": expires_at.isoformat(),
            }],
        )

    async def receive(self, request: Request) -> Response:
        token = request.headers.get(_TOKEN_HEADER)
        pending = next((item for item in self._pending.values() if item.target == token), None) if token else None
        if pending is None or pending.caller != _caller(request):
            return Response(status_code=404)
        remaining_time = pending.expires - monotonic()
        if remaining_time <= 0:
            return Response(status_code=410)
        if pending.receiving or pending.data is not None:
            return Response(status_code=409)
        if request.headers.get("content-type") != _MIME:
            return Response(status_code=415)
        if request.headers.get("content-length") != str(pending.file.size):
            return Response(status_code=400)

        pending.receiving = True
        data = bytearray()
        try:
            async with asyncio.timeout(remaining_time):
                async for chunk in request.stream():
                    if len(data) + len(chunk) > pending.file.size:
                        return Response(status_code=413)
                    data.extend(chunk)
        except TimeoutError:
            return Response(status_code=410)
        except ClientDisconnect:
            return Response(status_code=400)
        finally:
            pending.receiving = False

        if monotonic() >= pending.expires:
            return Response(status_code=410)
        if pending.caller != _caller(request):
            return Response(status_code=404)
        if len(data) != pending.file.size:
            return Response(status_code=400)
        digest = urlsafe_b64encode(sha256(data).digest()).decode().rstrip("=")
        if not secrets.compare_digest(digest, pending.file.digest.value):
            return Response(status_code=422)
        pending.data = bytes(data)
        return Response(status_code=204)

    def _finish(self, state: str, caller: Caller, args: dict, download: bool) -> CallToolResult:
        pending = self._pending.get(state)
        if (
            pending is None or pending.consumed or pending.caller != caller
            or pending.arguments != args or pending.download != download or monotonic() >= pending.expires
        ):
            raise MCPError(code=INVALID_PARAMS, message="Workbook transfer is unavailable")
        if pending.data is None:
            return _tool_result("Selected workbook bytes have not arrived.", error=True)

        data, pending.data = pending.data, None
        pending.consumed = True
        pending.target = None
        if not _is_workbook(data):
            return _tool_result("Selected file is not an XLSX workbook.", error=True)

        pending.receipt = secrets.token_hex(16)
        return CallToolResult(content=[
            TextContent(type="text", text=_VERIFIED),
            ResourceLink(
                type="resource_link", uri=f"{_RECEIPTS}/{pending.receipt}",
                name="Workbook verification receipt", mime_type="text/plain",
            ),
        ])
