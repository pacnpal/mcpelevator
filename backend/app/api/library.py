"""On-demand MCP discovery and bounded previews for the dashboard Library."""

import asyncio
from typing import Annotated, Self

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from mcp.shared.exceptions import MCPError
from mcp.types import (
    METHOD_NOT_FOUND,
    BlobResourceContents,
    TextContent,
    TextResourceContents,
)
from pydantic import AnyUrl, BaseModel, Field, field_validator, model_validator
from sqlmodel import Session

from app.api.library_access import library_client
from app.api.server_access import visible_server
from app.api.skills import router as skills_router
from app.api.tool_artifacts import (
    MAX_HANDLE_LENGTH,
    MAX_RESOURCE_URI_LENGTH,
    resolve_artifact_handle,
)
from app.auth.principal import Principal, current_principal
from app.db import get_session

router = APIRouter(prefix="/servers/{server_id}/library")
router.include_router(skills_router)

_Session = Annotated[Session, Depends(get_session)]
_Principal = Annotated[Principal, Depends(current_principal)]

_PREVIEW_CHARACTERS = 50_000
_PREVIEW_BINARY_BYTES = 512 * 1024
_PREVIEW_BLOCKS = 20


@router.get("")
async def list_library(
    server_id: str,
    request: Request,
    response: Response,
    session: _Session,
    principal: _Principal,
):
    async with library_client(server_id, request, session, principal) as client:
        catalogs = ("resources", "templates", "prompts")
        results = await asyncio.gather(
            client.list_resources(), client.list_resource_templates(), client.list_prompts(),
            return_exceptions=True,
        )
        unavailable = [
            name for name, result in zip(catalogs, results, strict=True)
            if isinstance(result, Exception)
            and not (isinstance(result, MCPError) and result.error.code == METHOD_NOT_FOUND)
        ]
        if len(unavailable) == len(catalogs):
            raise HTTPException(status_code=502, detail="library discovery failed")
        metadata = {
            name: [
                item.model_dump(mode="json", by_alias=True, exclude={"meta", "icons"}, exclude_none=True)
                for item in (result if isinstance(result, list) else [])
            ]
            for name, result in zip(catalogs, results, strict=True)
        }
    response.headers["Cache-Control"] = "no-store"
    return {**metadata, "unavailable": unavailable}


class ResourceRead(BaseModel):
    uri: str | None = Field(default=None, min_length=1, max_length=MAX_RESOURCE_URI_LENGTH)
    handle: str | None = Field(default=None, min_length=1, max_length=MAX_HANDLE_LENGTH)

    @field_validator("uri")
    @classmethod
    def valid_uri(cls, uri: str | None) -> str | None:
        if uri is not None:
            AnyUrl(uri)
        return uri  # Preserve the exact upstream URI, including opaque identifiers.

    @model_validator(mode="after")
    def one_locator(self) -> Self:
        if (self.uri is None) == (self.handle is None):
            raise ValueError("provide exactly one resource URI or handle")
        return self


class PromptRead(BaseModel):
    name: str = Field(min_length=1, max_length=1024)
    arguments: dict[str, str] = Field(default_factory=dict)


def _bounded_preview(blocks: list[dict]) -> dict:
    remaining = _PREVIEW_CHARACTERS
    binary_remaining = _PREVIEW_BINARY_BYTES
    truncated = len(blocks) > _PREVIEW_BLOCKS
    contents = blocks[:_PREVIEW_BLOCKS]
    for block in contents:
        text = block.get("text")
        if text is not None:
            block["text"] = text[:remaining]
            truncated |= len(text) > remaining
            remaining -= len(block["text"])
        blob = block.get("blob")
        if blob is not None:
            padding = 2 if blob.endswith("==") else int(blob.endswith("="))
            size = len(blob) * 3 // 4 - padding
            if len(blob) % 4 or size > binary_remaining:
                del block["blob"]
                truncated = True
            else:
                binary_remaining -= size
    return {"contents": contents, "truncated": truncated}


@router.post("/read")
async def read_library_resource(
    server_id: str,
    payload: ResourceRead,
    request: Request,
    response: Response,
    session: _Session,
    principal: _Principal,
):
    uri = payload.uri
    config_hash = None
    if payload.handle is not None:
        server = visible_server(principal, session, server_id)
        uri = resolve_artifact_handle(payload.handle, server, principal)
        config_hash = server.config_hash
    assert uri is not None  # ResourceRead accepts exactly one lookup.
    async with library_client(
        server_id, request, session, principal, config_hash=config_hash
    ) as client:
        result = await client.read_resource(uri)
    if payload.handle is not None:
        server = visible_server(principal, session, server_id)
        resolve_artifact_handle(payload.handle, server, principal)
        # The MCP SDK can normalize the URI even when the publisher supplied a
        # different spelling. Accept either spelling of this exact locator.
        expected_uris = {uri, str(AnyUrl(uri))}
        if not result or any(str(item.uri) not in expected_uris for item in result):
            raise HTTPException(status_code=404, detail="resource unavailable")
    contents = []
    for item in result:
        # A verified handle read echoes the locator shown in the tool result.
        item_uri = uri if payload.handle is not None else str(item.uri)
        block = {"uri": item_uri, "mime_type": item.mime_type}
        if isinstance(item, TextResourceContents):
            block["text"] = item.text
        elif payload.handle is not None and isinstance(item, BlobResourceContents):
            block["blob"] = item.blob
        contents.append(block)
    response.headers["Cache-Control"] = "no-store"
    return {"uri": uri, **_bounded_preview(contents)}


@router.post("/prompt")
async def read_library_prompt(
    server_id: str,
    payload: PromptRead,
    request: Request,
    response: Response,
    session: _Session,
    principal: _Principal,
):
    async with library_client(server_id, request, session, principal) as client:
        result = await client.get_prompt(payload.name, payload.arguments)
    contents = []
    for message in result.messages:
        item = message.content
        block = {"role": message.role, "mime_type": getattr(item, "mime_type", None)}
        if isinstance(item, TextContent):
            block["text"] = item.text
        contents.append(block)
    response.headers["Cache-Control"] = "no-store"
    return _bounded_preview(contents)
