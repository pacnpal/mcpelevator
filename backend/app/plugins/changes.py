"""Caller-scoped guarded edits delegated to an approved workspace provider."""

import secrets
import time
from typing import Annotated, Literal

from app.api.servers import _live_state
from app.auth import policy
from app.auth.principal import Principal, current_principal, refresh
from app.config import get_settings
from app.db import get_session, repo
from app.diagnostics import diagnose
from app.plugins.blueprints import WireModel, approved_packages, catalog, package_pins
from app.plugins.publication import caller_key
from app.plugins.worker import capacity, invoke
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import Field, RootModel
from sqlalchemy import JSON, Column, text
from sqlmodel import Field as DBField
from sqlmodel import Session, SQLModel

router = APIRouter(prefix="/{namespace}/{name}/servers/{server_id}/changes")
reviews = APIRouter(prefix="/changes")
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


class NativeTargetStatus(WireModel):
    application: Literal["connected", "disconnected", "unknown"] = "unknown"
    document: Literal["open", "closed", "unknown"] = "unknown"
    execution_target: Literal["available", "unavailable", "unknown"] = "unknown"


class NativeInspection(WireModel):
    native_locator: Annotated[str, Field(min_length=1, max_length=2048)] | None = None
    native_target: NativeTargetStatus | None = None


class Inspection(NativeInspection):
    before: Source
    expected_revision: Identifier | None = None
    precondition: Literal["atomic", "unsupported"]


class Unavailable(NativeInspection):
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
    # Legacy proposals have no provable preview time and expire on upgrade.
    expires_at: float = 0
    receipt: dict | None = DBField(default=None, sa_column=Column(JSON))


def workspace_directory(root, provider, server):
    return root / "workspaces" / provider / server.id / str(server.owner_generation)


def binding(session, principal, namespace, name, server_id):
    server = policy.require_visible_server(
        principal, repo.get_server(session, server_id)
    )
    key = f"{namespace}/{name}"
    approved = approved_packages(session)
    selected = catalog(session, approved).get(key)
    if selected is None or "workspace.change" not in selected[0].package.requests:
        raise HTTPException(404, "Workspace provider unavailable")
    directory = workspace_directory(get_settings().data_dir.resolve(), key, server)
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


async def inspect_target(installed, directory, target):
    with capacity(installed.id):
        inspection = await call(
            installed,
            "previewChange",
            {"workspace": str(directory), "target": target},
            RootModel[Inspection | Unavailable],
        )
    return inspection.root


async def target_diagnostics(request, session, principal, server_id, installed, directory, target):
    server = policy.require_visible_server(principal, repo.get_server(session, server_id))
    state, *_ = _live_state(server, request.app.state.supervisor, session)
    session.close()
    report = await diagnose(request, server, principal, state)
    observation = NativeInspection()
    if target is not None:
        try:
            observation = await inspect_target(installed, directory, target)
        except HTTPException:
            pass
    return report, observation


def inspection_caller(session, principal):
    caller = refresh(session, principal)
    if caller is None:
        raise HTTPException(401, "Credential expired")
    return caller


def native_fields(observation):
    return {
        "native_locator": observation.native_locator,
        "native_target": (observation.native_target or NativeTargetStatus()).model_dump(),
    }


@router.post("/inspect")
async def inspect(
    namespace: str, name: str, server_id: str, body: Target,
    session: Database, principal: Caller, request: Request, response: Response,
):
    response.headers["Cache-Control"] = "no-store"
    installed, directory, stamp = binding(session, principal, namespace, name, server_id)
    report, observation = await target_diagnostics(
        request, session, principal, server_id, installed, directory, body.model_dump()
    )
    caller = inspection_caller(session, principal)
    _, _, current_stamp = binding(session, caller, namespace, name, server_id)
    if current_stamp != stamp:
        raise HTTPException(409, "Workspace binding changed")
    return {**report, **native_fields(observation)}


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
    inspection = await inspect_target(installed, directory, target)
    principal = authorize_write(session, principal)
    _, _, current_stamp = binding(session, principal, namespace, name, server_id)
    if current_stamp != stamp:
        raise HTTPException(409, "Workspace binding changed")
    native = inspection.model_dump(include={"native_locator", "native_target"}, exclude_none=True)
    if isinstance(inspection, Unavailable):
        return {"status": "unavailable", "target": target, **native}
    plan = {
        "target": target,
        **inspection.model_dump(exclude={"native_locator", "native_target"}),
        "replacement": body.replacement,
    }
    if inspection.native_locator is not None:
        plan["native_locator"] = inspection.native_locator
    if inspection.precondition != "atomic" or inspection.expected_revision is None:
        return {"status": "draft", **plan, **native}
    operation = WorkspaceChange(
        id=secrets.token_urlsafe(24),
        caller=caller_key(principal),
        server_id=server_id,
        binding=stamp,
        blueprint=f"{namespace}/{name}",
        plan=plan,
        expires_at=time.time() + 24 * 60 * 60,
    )
    session.add(operation)
    session.commit()
    return {
        "status": "preview",
        "operation_id": operation.id,
        "review_url": f"/?review={operation.id}",
        "expires_at": operation.expires_at,
        **plan,
        **native,
    }


def expired(operation):
    return operation.receipt is None and time.time() >= operation.expires_at


def owned_review(session, principal, operation_id):
    operation = session.get(WorkspaceChange, operation_id)
    if operation is None or operation.caller != caller_key(principal):
        raise HTTPException(404, "Edit unavailable")
    namespace, name = operation.blueprint.split("/")
    installed, directory, stamp = binding(
        session, principal, namespace, name, operation.server_id
    )
    if operation.binding["owner_generation"] != stamp["owner_generation"]:
        raise HTTPException(404, "Edit unavailable")
    if operation.binding != stamp:
        raise HTTPException(409, "Reviewed binding changed")
    return operation, installed, directory


@reviews.get("/{operation_id}")
def review(operation_id: str, session: Database, principal: Caller, response: Response):
    response.headers["Cache-Control"] = "no-store"
    operation, _, _ = owned_review(session, principal, operation_id)
    if expired(operation):
        return {"status": "expired"}
    return {
        "expires_at": operation.expires_at,
        "operation_id": operation.id,
        "server_id": operation.server_id,
        "blueprint": operation.blueprint,
        **operation.plan,
        **(operation.receipt or {"status": "pending"}),
    }


@reviews.post("/{operation_id}/diagnostics")
async def review_diagnostics(
    operation_id: str, session: Database, principal: Caller, request: Request, response: Response
):
    response.headers["Cache-Control"] = "no-store"
    operation, installed, directory = owned_review(session, principal, operation_id)
    if expired(operation):
        raise HTTPException(410, "Review expired")
    locator = operation.plan.get("native_locator")
    report, observation = await target_diagnostics(
        request, session, principal, operation.server_id, installed, directory,
        operation.plan["target"] if locator else None,
    )
    caller = inspection_caller(session, principal)
    reviewed, _, _ = owned_review(session, caller, operation_id)
    if expired(reviewed):
        raise HTTPException(410, "Review expired")
    if observation.native_locator != locator:
        observation = NativeInspection()
    return {**report, **native_fields(observation)}


@reviews.post("/{operation_id}/decline")
def decline(operation_id: str, session: Database, principal: Caller):
    principal = authorize_write(session, principal)
    operation, _, _ = owned_review(session, principal, operation_id)
    if expired(operation):
        return {"status": "expired"}
    if operation.receipt is None:
        operation.receipt = {"status": "declined"}
        session.add(operation)
        session.commit()
    return operation.receipt


class DecisionRecorded(Exception):
    def __init__(self, receipt):
        self.receipt = receipt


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
    operation, installed, directory = owned_review(session, principal, operation_id)
    if operation.server_id != server_id or operation.blueprint != f"{namespace}/{name}":
        raise HTTPException(404, "Edit unavailable")
    stamp = operation.binding
    if expired(operation):
        return {"status": "expired"}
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
            **{key: value for key, value in operation.plan.items() if key != "native_locator"},
        }
        with capacity(installed.id):
            # Another gateway can decide or revoke access during the worker handshake.
            # Serialize the final authority check and durable claim immediately before send.
            session.commit()
            write_attempted = False

            def mark_attempt():
                nonlocal write_attempted
                with Session(session.get_bind()) as claim:
                    current = authorize_write(claim, principal)
                    reviewed, _, _ = owned_review(claim, current, operation_id)
                    if reviewed.receipt is not None:
                        raise DecisionRecorded(reviewed.receipt)
                    if expired(reviewed):
                        raise DecisionRecorded({"status": "expired"})
                    reviewed.receipt = uncertain
                    claim.add(reviewed)
                    claim.commit()
                write_attempted = True

            try:
                result = await call(
                    installed,
                    "applyChange",
                    params,
                    RootModel[Applied | Conflict],
                    before_write=mark_attempt,
                )
            except DecisionRecorded as decision:
                return decision.receipt
            except HTTPException:
                if write_attempted:
                    return uncertain
                raise
    operation.receipt = result.model_dump(exclude_none=True)
    session.add(operation)
    session.commit()
    return operation.receipt
