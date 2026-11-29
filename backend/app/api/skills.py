"""Inspect skills from the selected live Server as the dashboard caller."""

import base64
import binascii
import hashlib
import json
from collections import OrderedDict
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastmcp.skills import SkillsClientExtension
from fastmcp.skills._snapshot import parse_frontmatter
from mcp.types import TextResourceContents
from pydantic import BaseModel, Field
from sqlmodel import Session

from app.api.library_access import library_client
from app.api.server_access import visible_server
from app.auth.principal import Principal, current_principal
from app.bridge.skills import negotiated_settings
from app.db import get_session

router = APIRouter(prefix="/skills")
_Session = Annotated[Session, Depends(get_session)]
_Principal = Annotated[Principal, Depends(current_principal)]


@asynccontextmanager
async def skill_client(server_id, request, session, principal):
    server = visible_server(principal, session, server_id)
    actor = (
        principal.user_id,
        principal.name,
        principal.token_id,
        principal.session_id,
        principal.identity,
    )
    origin = (actor, server_id, server.owner_id, server.config_hash)
    async with library_client(
        server_id,
        request,
        session,
        principal,
        config_hash=server.config_hash,
        extensions=[SkillsClientExtension()],
    ) as client:
        yield client, origin


@router.get("")
async def list_skills(
    server_id: str,
    request: Request,
    response: Response,
    session: _Session,
    principal: _Principal,
    cursor: str | None = None,
):
    async with skill_client(server_id, request, session, principal) as (client, origin):
        settings = negotiated_settings(client)
        if settings is None:
            raise HTTPException(501, "Server does not advertise Skills")
        result = await client.list_skills_mcp(cursor=cursor, cache_mode="bypass")
        for entry in result.skills:
            revoke_changed(origin, entry)
        response.headers["Cache-Control"] = "no-store"
        return {
            **result.model_dump(mode="json", by_alias=True),
            "protocol": client.protocol_version,
            "directoryRead": settings.get("directoryRead") is True,
        }


class Root(BaseModel):
    uri: str = Field(min_length=1, max_length=8192)


class FileRead(Root):
    file: str = Field(min_length=1, max_length=8192)
    revision: str | None = None


async def current_entry(client, uri):
    if negotiated_settings(client) is None:
        raise HTTPException(501, "Server does not advertise Skills")
    entry = await client.get_skill(uri, cache_mode="bypass")
    if entry.uri != uri:
        raise HTTPException(502, "Server returned a different skill")
    if entry.resources != "dynamic" and (
        len(entry.resources) > 512
        or sum(file.size for file in entry.resources) > 16 * 1024 * 1024
    ):
        raise HTTPException(413, "Skill exceeds 512 files or 16 MiB")
    return entry


def content_revision(origin, entry):
    if entry.resources == "dynamic":
        return None
    manifest = sorted((item.uri, item.size, item.digest) for item in entry.resources)
    description = [origin, entry.uri, entry.frontmatter.root, manifest]
    return hashlib.sha256(json.dumps(description, sort_keys=True).encode()).hexdigest()


@router.post("/inspect")
async def inspect_skill(
    server_id: str,
    payload: Root,
    request: Request,
    response: Response,
    session: _Session,
    principal: _Principal,
):
    async with skill_client(server_id, request, session, principal) as (client, origin):
        entry = await current_entry(client, payload.uri)
        revoke_changed(origin, entry)
        response.headers["Cache-Control"] = "no-store"
        return {
            "skill": entry.model_dump(mode="json", by_alias=True),
            "revision": content_revision(origin, entry),
        }


@router.post("/read")
async def preview_file(
    server_id: str,
    payload: FileRead,
    request: Request,
    response: Response,
    session: _Session,
    principal: _Principal,
):
    async with skill_client(server_id, request, session, principal) as (client, origin):
        entry = await current_entry(client, payload.uri)
        revoke_changed(origin, entry)
        if payload.revision != content_revision(origin, entry):
            raise HTTPException(409, "Skill changed. Review the current manifest.")
        try:
            block = await verified_file(client, entry, payload.file)
        except FileIntegrityError:
            _approved.pop((*origin, entry.uri), None)
            raise
        response.headers["Cache-Control"] = "no-store"
        return block.model_dump(mode="json", by_alias=True, exclude_none=True)


class FileIntegrityError(HTTPException):
    """The Server supplied content that cannot be verified against the manifest."""


async def verified_file(client, entry, uri):
    record = (
        next((item for item in entry.resources if item.uri == uri), None)
        if entry.resources != "dynamic"
        else None
    )
    if record is None and not (entry.resources == "dynamic" and uri == entry.uri):
        raise HTTPException(422, "File is outside the declared manifest")
    blocks = await client.read_resource(uri)
    if len(blocks) != 1 or str(blocks[0].uri) != uri:
        raise FileIntegrityError(502, "Server returned a different resource")
    block = blocks[0]
    if isinstance(block, TextResourceContents):
        data = block.text.encode()
    else:
        try:
            data = base64.b64decode(block.blob, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise FileIntegrityError(502, "Invalid base64 in resource") from exc
    if len(data) > 16 * 1024 * 1024:
        raise FileIntegrityError(413, "Skill exceeds the 16 MiB limit")
    if record and (
        len(data) != record.size
        or "sha256:" + hashlib.sha256(data).hexdigest() != record.digest
    ):
        raise FileIntegrityError(409, f"Manifest verification failed for {uri}")
    if uri == entry.uri:
        try:
            frontmatter = parse_frontmatter(data)
        except ValueError as exc:
            raise FileIntegrityError(409, "Invalid SKILL.md frontmatter") from exc
        if json.dumps(frontmatter.root, sort_keys=True) != json.dumps(
            entry.frontmatter.root, sort_keys=True
        ):
            raise FileIntegrityError(
                409, "SKILL.md frontmatter differs from the manifest"
            )
    return block


class Approval(Root):
    revision: str


# Approval is local to the running host. Eviction requires a fresh review.
_approved = OrderedDict()


def revoke_changed(origin, entry):
    key = (*origin, entry.uri)
    approval = _approved.get(key)
    if approval and approval[0] != content_revision(origin, entry):
        del _approved[key]


def file_digests(entry):
    return {file.uri: file.digest for file in entry.resources}


@router.post("/approve")
async def approve_skill(
    server_id: str,
    payload: Approval,
    request: Request,
    response: Response,
    session: _Session,
    principal: _Principal,
):
    async with skill_client(server_id, request, session, principal) as (client, origin):
        entry = await current_entry(client, payload.uri)
        key = (*origin, entry.uri)
        if content_revision(origin, entry) != payload.revision:
            raise HTTPException(409, "Review the current manifest before approving")
    _approved[key] = (payload.revision, file_digests(entry))
    _approved.move_to_end(key)
    if len(_approved) > 128:
        _approved.popitem(last=False)
    response.headers["Cache-Control"] = "no-store"
    return {"approved": True}


@router.post("/load")
async def load_skill(
    server_id: str,
    payload: Root,
    request: Request,
    response: Response,
    session: _Session,
    principal: _Principal,
):
    async with skill_client(server_id, request, session, principal) as (client, origin):
        entry = await current_entry(client, payload.uri)
        key = (*origin, entry.uri)
        approved = _approved.get(key)
        if approved is None:
            raise HTTPException(409, "Review and approve this skill before loading")
        if approved[0] != content_revision(origin, entry):
            del _approved[key]
            current = file_digests(entry) if entry.resources != "dynamic" else {}
            changed = next(
                (
                    uri
                    for uri in sorted(current.keys() | approved[1].keys())
                    if current.get(uri) != approved[1].get(uri)
                ),
                entry.uri,
            )
            raise HTTPException(409, f"Review the changed skill file: {changed}")
        try:
            block = await verified_file(client, entry, entry.uri)
        except HTTPException:
            _approved.pop(key, None)
            raise
        response.headers["Cache-Control"] = "no-store"
        return block.model_dump(mode="json", by_alias=True, exclude_none=True)
