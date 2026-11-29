"""Caller-facing, read-only authoring operations."""

import secrets
from typing import Annotated

from app.auth import policy
from app.auth.principal import Principal, current_principal, refresh
from app.db import get_engine, get_session, repo
from app.plugins.blueprints import WireModel, collisions, dependencies, packages
from app.plugins.worker import FRAME, dispatch
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import ValidationError
from sqlmodel import Session

router = APIRouter(prefix="/blueprints")
Database = Annotated[Session, Depends(get_session)]


def catalog(session):
    approved = {p.id: p for p in packages() if p.review(session)["enabled"]}
    ambiguous = collisions(approved.values())
    approved = {
        k: p for k, p in approved.items() if ambiguous.isdisjoint(p.blueprint_ids)
    }
    entries = {}
    for item in approved.values():
        try:
            dependencies(item, approved)
        except HTTPException:
            continue
        for blueprint in item.package.contributes:
            entries[f"{item.package.id}/{blueprint.id}"] = (item, blueprint)
    return entries


@router.get("")
def blueprints(session: Database):
    return [
        {"id": key, "inputSchema": b.inputSchema}
        for key, (_, b) in catalog(session).items()
    ]


class PreviewRequest(WireModel):
    input: dict
    target: str | None = None


async def bounded_input(request: Request):
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > FRAME:
            raise HTTPException(413, "Preview frame too large")
        raw.extend(chunk)
    try:
        return PreviewRequest.model_validate_json(raw)
    except ValidationError:
        raise HTTPException(422, "Invalid preview request") from None


@router.post(
    "/{namespace}/{name}/preview",
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {"schema": PreviewRequest.model_json_schema()}
            },
        }
    },
)
async def preview(
    namespace: str,
    name: str,
    body: Annotated[PreviewRequest, Depends(bounded_input)],
    session: Database,
    principal: Annotated[Principal, Depends(current_principal)],
):
    key = f"{namespace}/{name}"
    selected = catalog(session).get(key)
    if selected is None:
        raise HTTPException(404, "Blueprint unavailable")
    installed, blueprint = selected
    blueprint.inputSchema.check(body.input)
    handles = {}
    if body.target is not None:
        if "server.name" not in installed.package.requests:
            raise HTTPException(403, "Service grant required")
        policy.require_visible_server(principal, repo.get_server(session, body.target))
        handles["server.name"] = secrets.token_urlsafe(32)

    def read_handle(handle):
        if not handles or handle != handles["server.name"]:
            raise HTTPException(403, "Invalid service handle")
        with Session(get_engine()) as current:
            caller = refresh(current, principal)
            if caller is None:
                raise HTTPException(401, "Credential expired")
            if catalog(current).get(key) != selected:
                raise HTTPException(409, "Blueprint approval changed")
            return policy.require_visible_server(
                caller, repo.get_server(current, body.target)
            ).name

    try:
        return await dispatch(
            installed.package.worker,
            key,
            body.input,
            handles,
            read_handle,
            blueprint.inputSchema.properties,
        )
    except (ValueError, OSError, KeyError, RecursionError):
        raise HTTPException(502, "Authoring worker failed") from None
