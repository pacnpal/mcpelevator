"""Resolve declarative dashboard controls against the caller's published Server."""

import hashlib
import json
from typing import Annotated

from app.auth import policy
from app.auth.principal import Principal, current_principal, refresh
from app.db import get_session, repo
from app.plugins.blueprints import (
    DashboardCommand,
    DashboardSlot,
    WireModel,
    approved_packages,
    catalog,
    package_pins,
)
from app.plugins.publication import edit_revision, pins_are_current, server_revision
from app.registry import service
from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field
from sqlmodel import Session

router = APIRouter(prefix="/servers/{server_id}/dashboard")
Database = Annotated[Session, Depends(get_session)]
Caller = Annotated[Principal, Depends(current_principal)]


def resolve(session, caller, server_id):
    server = policy.require_visible_server(caller, repo.get_server(session, server_id))
    revision = server_revision(session, server)
    if revision is None:
        return revision, []
    approved = approved_packages(session)
    selected = catalog(session, approved).get(revision.blueprint)
    if not selected or not pins_are_current(
        revision.pins, package_pins(selected[0], approved), approved
    ):
        return revision, []

    server_binding = (
        server.id,
        server.owner_generation,
        edit_revision(session, server),
    )
    slots = []
    for item in approved.values():
        if item.id != selected[0].id and selected[0].id not in item.package.requires:
            continue
        commands = {
            c.id
            for c in item.package.contributes
            if isinstance(c, DashboardCommand) and c.operation in item.package.requests
        }
        entries = [
            s
            for s in item.package.contributes
            if isinstance(s, DashboardSlot)
            and s.target == revision.blueprint
            and s.action.command in commands
        ]
        if not entries:
            continue
        try:
            pins = package_pins(item, approved)
        except HTTPException:
            continue
        binding = hashlib.sha256(
            json.dumps(
                [*server_binding, pins],
                sort_keys=True,
            ).encode()
        ).hexdigest()
        namespace = item.package.id
        for slot in entries:
            slots.append(
                {
                    "id": f"{namespace}/{slot.id}",
                    "order": slot.order,
                    "title": slot.title,
                    "control": slot.control.model_dump(),
                    "action": {
                        "label": slot.action.label,
                        "command": f"{namespace}/{slot.action.command}",
                    },
                    "binding": binding,
                }
            )
    slots.sort(key=lambda slot: (slot["order"], slot["id"]))
    return revision, slots


@router.get("")
def detail_slots(server_id: str, session: Database, principal: Caller):
    _, slots = resolve(session, principal, server_id)
    return slots


class ResourceFilter(WireModel):
    query: str = Field(max_length=256)


class Invocation(WireModel):
    binding: str = Field(pattern=r"^[0-9a-f]{64}$")
    arguments: ResourceFilter


@router.post("/commands/{namespace}/{name}")
def invoke(
    server_id: str,
    namespace: str,
    name: str,
    body: Invocation,
    session: Database,
    principal: Caller,
):
    with service.config_write_lock():
        session.rollback()
        caller = refresh(session, principal)
        if caller is None:
            raise HTTPException(401, "Credential expired")
        revision, slots = resolve(session, caller, server_id)
        for slot in slots:
            if slot["action"]["command"] == f"{namespace}/{name}":
                if slot["binding"] != body.binding:
                    raise HTTPException(
                        409,
                        "Dashboard contribution changed. Refresh the Server detail.",
                    )
                query = body.arguments.query.casefold()
                return {
                    "resources": [
                        uri
                        for uri in revision.plan["resources"]
                        if query in uri.casefold()
                    ]
                }
        raise HTTPException(404, "Command unavailable")
