"""Caller-scoped guarded edits delegated to an approved workspace provider."""

import secrets
from typing import Annotated, Literal

from app.auth import policy
from app.auth.principal import Principal, current_principal, refresh
from app.config import get_settings
from app.db import get_session, repo
from app.plugins.blueprints import WireModel, approved_packages, catalog, package_pins
from app.plugins.publication import caller_key
from app.plugins.worker import capacity, invoke
from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field, RootModel
from sqlalchemy import JSON, Column, text
from sqlmodel import Field as DBField
from sqlmodel import Session, SQLModel

router = APIRouter(prefix="/{namespace}/{name}/servers/{server_id}/changes")
Database = Annotated[Session, Depends(get_session)]
Caller = Annotated[Principal, Depends(current_principal)]
Identifier = Annotated[str, Field(min_length=1, max_length=256)]
Source = Annotated[str, Field(max_length=65536)]


class Target(WireModel):
    document: Identifier
    execution_target: Identifier
    cell: Identifier


class Edit(Target):
    replacement: Source


class Inspection(WireModel):
    before: Source
    expected_revision: Identifier | None = None
    precondition: Literal["atomic", "unsupported"]


class Unavailable(WireModel):
    status: Literal["unavailable"]


class Conflict(WireModel):
    status: Literal["conflict"]


class Applied(WireModel):
    status: Literal["applied"]
    revision: Identifier | None = None
    undo_receipt: Identifier | None = None


class WorkspaceChange(SQLModel, table=True):
    id: str = DBField(primary_key=True)
    caller: str
    server_id: str
    blueprint: str
    binding: dict = DBField(sa_column=Column(JSON))
    plan: dict = DBField(sa_column=Column(JSON))
    receipt: dict | None = DBField(default=None, sa_column=Column(JSON))


def binding(session, principal, namespace, name, server_id):
    server = policy.require_visible_server(
        principal, repo.get_server(session, server_id)
    )
    key = f"{namespace}/{name}"
    approved = approved_packages(session)
    selected = catalog(session, approved).get(key)
    if selected is None or "workspace.change" not in selected[0].package.requests:
        raise HTTPException(404, "Workspace provider unavailable")
    directory = (
        get_settings().data_dir.resolve()
        / "workspaces"
        / key
        / server.id
        / str(server.owner_generation)
    )
    stamp = {
        "owner_generation": server.owner_generation,
        "config_hash": server.config_hash,
        "pins": package_pins(selected[0], approved),
    }
    return selected[0], directory, stamp


def authorize_write(session, principal):
    session.rollback()
    session.execute(text("BEGIN IMMEDIATE"))
    caller = refresh(session, principal)
    if caller is None:
        raise HTTPException(401, "Credential expired")
    return caller


async def call(installed, method, params, model, *, before_write=None):
    try:
        return await invoke(
            installed.package.worker,
            method,
            params,
            model.model_validate,
            request_id=method,
            before_write=before_write,
        )
    except (ValueError, OSError, KeyError, RecursionError):
        raise HTTPException(502, "Workspace provider unavailable") from None


@router.post("/preview")
async def preview(
    namespace: str,
    name: str,
    server_id: str,
    body: Edit,
    session: Database,
    principal: Caller,
):
    installed, directory, stamp = binding(
        session, principal, namespace, name, server_id
    )
    target = body.model_dump(exclude={"replacement"})
    with capacity(installed.id):
        snapshot = await call(
            installed,
            "previewChange",
            {
                "workspace": str(directory),
                "target": target,
            },
            RootModel[Inspection | Unavailable],
        )
    principal = authorize_write(session, principal)
    _, _, current_stamp = binding(session, principal, namespace, name, server_id)
    if current_stamp != stamp:
        raise HTTPException(409, "Workspace binding changed")
    inspection = snapshot.root
    if isinstance(inspection, Unavailable):
        return {"status": "unavailable", "target": target}
    plan = {
        "target": target,
        **inspection.model_dump(),
        "replacement": body.replacement,
    }
    if inspection.precondition != "atomic" or inspection.expected_revision is None:
        return {"status": "draft", **plan}
    operation = WorkspaceChange(
        id=secrets.token_urlsafe(24),
        caller=caller_key(principal),
        server_id=server_id,
        binding=stamp,
        blueprint=f"{namespace}/{name}",
        plan=plan,
    )
    session.add(operation)
    session.commit()
    return {"status": "preview", "operation_id": operation.id, **plan}


@router.post("/{operation_id}/apply")
async def apply(
    namespace: str,
    name: str,
    server_id: str,
    operation_id: str,
    session: Database,
    principal: Caller,
):
    # Serialize the authority check and claim, including across gateway processes.
    principal = authorize_write(session, principal)
    installed, directory, stamp = binding(
        session, principal, namespace, name, server_id
    )
    operation = session.get(WorkspaceChange, operation_id)
    if (
        operation is None
        or operation.caller != caller_key(principal)
        or operation.server_id != server_id
        or operation.binding["owner_generation"] != stamp["owner_generation"]
        or operation.blueprint != f"{namespace}/{name}"
    ):
        raise HTTPException(404, "Edit unavailable")
    if operation.binding != stamp:
        raise HTTPException(409, "Reviewed binding changed")
    uncertain = {"status": "reconciliation_required"}
    if operation.receipt == uncertain:
        # Never replay an unacknowledged write. Release the lock while the provider
        # checks for an authoritative receipt for this exact operation.
        session.commit()
        with capacity(installed.id):
            try:
                lookup = await call(
                    installed,
                    "lookupChange",
                    {"workspace": str(directory), "operation_id": operation_id},
                    RootModel[Applied | Conflict | None],
                )
            except HTTPException:
                return uncertain
        if lookup.root is None:
            return uncertain
        principal = authorize_write(session, principal)
        _, _, current = binding(session, principal, namespace, name, server_id)
        if current != stamp:
            raise HTTPException(409, "Reviewed binding changed")
        result = lookup.root
    elif operation.receipt is not None:
        return operation.receipt
    else:
        params = {
            "workspace": str(directory),
            "operation_id": operation_id,
            **operation.plan,
        }
        with capacity(installed.id):
            # A crash or cancellation after dispatch leaves this durable, non-replayable state.
            operation.receipt = uncertain
            session.add(operation)
            session.commit()
            write_attempted = False

            def mark_attempt():
                nonlocal write_attempted
                write_attempted = True

            try:
                result = await call(
                    installed,
                    "applyChange",
                    params,
                    RootModel[Applied | Conflict],
                    before_write=mark_attempt,
                )
            except HTTPException:
                if write_attempted:
                    return uncertain
                operation.receipt = None
                session.add(operation)
                session.commit()
                raise
    operation.receipt = result.model_dump(exclude_none=True)
    session.add(operation)
    session.commit()
    return operation.receipt
