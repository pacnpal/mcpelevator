"""Discover approved blueprints and preview their authored definitions."""

import secrets
from typing import Annotated

from app.auth import policy
from app.auth.principal import Principal, current_principal, refresh
from app.db import get_engine, get_session, repo
from app.plugins import (
    changes,
    dashboard,
    detached,
    procedures,
    publication,
    rehearsal,
    workflow,
)
from app.plugins.blueprints import WireModel, approved_packages, catalog, package_pins
from app.plugins.notebook_comparison import CHART_URI, PROVIDER, TOOL, reviewed_guide
from app.plugins.publication_skills import skill_snapshot
from app.plugins.worker import FRAME, dispatch, require_configuration
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import ValidationError
from sqlmodel import Session

router = APIRouter(prefix="/blueprints")
router.include_router(dashboard.router)
router.include_router(rehearsal.router)
router.include_router(publication.router)
router.include_router(procedures.router)
router.include_router(changes.router)
router.include_router(changes.reviews)
Database = Annotated[Session, Depends(get_session)]


@router.get("")
def blueprints(session: Database, publishable: bool = False):
    approved = approved_packages(session)
    return [
        {
            "id": key,
            "inputSchema": b.inputSchema,
            **workflow.editor_metadata(b, package, approved),
        }
        for key, (package, b) in catalog(session, approved).items()
        if not publishable
        or {"server.publish", "server.plan"}.intersection(package.package.requests)
    ]


class EditTarget(WireModel):
    server_id: str
    revision: str
    upgrade: bool = False
    restore: str | None = None


async def review_workflow(graph, installed, blueprint, approved):
    if graph is None:
        return {}, {}
    steps = workflow.resolve_steps(graph, installed, approved, blueprint)
    reviewed = []
    step_pins = {}
    checked_configuration = set()
    for node in workflow.ordered_nodes(graph):
        provider, step = steps[node.step]
        if node.config and provider.id not in checked_configuration:
            await require_configuration(provider.package.worker, node.step)
            checked_configuration.add(provider.id)
        if step.target:
            step_pins.update(package_pins(provider, approved))
        reviewed.append({**node.model_dump(), "input": step.input, "output": step.output})
    return {"workflow": reviewed}, step_pins


class PreviewRequest(WireModel):
    edit: EditTarget | None = None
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
    approved = approved_packages(session)
    selected = catalog(session, approved).get(key)
    if selected is None:
        raise HTTPException(404, "Blueprint unavailable")
    installed, blueprint = selected
    pins = package_pins(installed, approved)
    target_id = body.target
    edit = None
    server = None
    if body.edit is not None:
        server = publication.editable_server(
            session, principal, key, body.edit.server_id, body.edit.revision
        )
        edit = {**body.edit.model_dump(), "generation": server.owner_generation}
        if body.edit.restore is not None:
            old = session.get(publication.PublishedRevision, body.edit.restore)
            if old is None or old.server_id != server.id or old.blueprint != key:
                raise HTTPException(404, "Revision unavailable")
            if body.edit.upgrade or body.target is not None or body.input:
                raise HTTPException(422, "Restore uses the saved definition")
            publication.require_restore_grants(old, installed, approved)
            publication.require_restore_tool_bindings(old.plan, server)
            publication.require_target(session, principal, old.target)
            graph = publication.Publication.model_validate(
                old.plan["publication"]
            ).workflow
            reviewed, _ = await review_workflow(graph, installed, blueprint, approved)
            edit["approval"] = {**pins, **{key: approved[key].pin for key in old.pins}}
            plan = publication.save_preview(
                session,
                principal,
                key,
                old.pins,
                old.plan,
                edit,
                old.target,
                old.authoring,
            )
            return {**plan, **reviewed, "input": old.authoring["input"]}
        saved = session.get(publication.PublishedRevision, server.command)
        if saved is None:
            raise HTTPException(409, "Published runtime revision is unavailable")
        # An edit can remove revoked optional packs. Switching an approved pin needs an upgrade.
        retained = {key: pin for key, pin in saved.pins.items() if key in approved}
        if not body.edit.upgrade and not publication.pins_are_current(retained, pins, approved):
            raise HTTPException(
                409, "Preview an explicit upgrade to change the plugin binding"
            )
        if saved.target and target_id is None and "server.name" in installed.package.requests:
            target_id = saved.target["id"]
    blueprint.inputSchema.check(body.input)
    template = None
    if blueprint.notebookProvider:
        try:
            portable = procedures.ProcedureInput.model_validate(body.input)
        except ValidationError:
            raise HTTPException(422, "Invalid notebook procedure selection") from None
        template = {"blueprint": key, "input": portable.model_dump(exclude_unset=True)}
    target = None
    comparison = None
    handles = {}
    if target_id is not None:
        if "server.name" not in installed.package.requests:
            raise HTTPException(403, "Service grant required")
        source = policy.require_visible_server(
            principal, repo.get_server(session, target_id)
        )
        target = {
            "id": source.id,
            "generation": source.owner_generation,
            "name": source.name,
        }
        if template and portable.comparison:
            owner = server.owner_id if server else principal.user_id
            if blueprint.notebookProvider != PROVIDER or source.owner_id != owner:
                raise HTTPException(422, "Choose your own Notebook Studio workspace")
            comparison = portable.comparison[0].model_dump()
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
                caller, repo.get_server(current, target_id)
            ).name

    try:
        plan = await dispatch(
            installed.package.worker,
            key,
            body.input,
            handles,
            read_handle,
            blueprint.inputSchema.properties,
            available_steps=workflow.granted_steps(blueprint, installed, approved),
        )
    except (ValueError, OSError, KeyError, RecursionError):
        raise HTTPException(502, "Authoring worker failed") from None
    if plan.detached is not None:
        if "server.plan" not in installed.package.requests:
            raise HTTPException(403, "Detached plan grant required")
        if edit is not None:
            raise HTTPException(422, "A published Server requires a publication plan")
        server = await run_in_threadpool(
            detached.prepare,
            session,
            principal,
            plan.detached,
            name=plan.title,
            source=f"blueprint:{key}",
        )
        plan.title = server.name
        plan.detached = detached.definition(server).launch
        return publication.save_preview(
            session, principal, key, pins, plan.model_dump(exclude_none=True), None, target, {}
        )
    if plan.publication is None:
        return plan.model_dump(exclude_none=True)
    if "server.publish" not in installed.package.requests:
        raise HTTPException(403, "Publication grant required")
    reviewed, step_pins = await review_workflow(plan.publication.workflow, installed, blueprint, approved)
    pins.update(step_pins)
    if comparison:
        if TOOL in plan.tools or CHART_URI in plan.resources or not reviewed.get("workflow"):
            raise HTTPException(422, "Comparison requires a notebook procedure workflow")
        step_id = comparison["step"]
        provider, step = workflow.granted_step(
            step_id, installed, workflow.providers(installed, approved, blueprint)
        )
        if step.input != "string" or step.output != "string":
            raise HTTPException(422, "Comparison step must accept and return JSON text")
        guide = await reviewed_guide(provider.package.worker, step_id)
        comparison["units"] = guide.units
        node = workflow.Node(id="compare", source="", step=step_id, prefix="")
        comparison["workflow"] = [node.model_dump()]
        pins.update(package_pins(provider, approved))
        plan.tools.append(TOOL)
        plan.resources.append(CHART_URI)
    skills = skill_snapshot(key, approved, plan, server, comparison=comparison)
    for skill in skills:
        pins.update(skill["pins"])
    procedure = {}
    if blueprint.notebookProvider:
        procedure["procedure"] = procedures.review_contract(
            blueprint.notebookProvider,
            target,
            installed,
            pins,
            catalog(session, approved),
            reviewed.get("workflow", []),
            portable.input_name,
        )
        if comparison:
            procedure["procedure"]["comparison"] = comparison
    receipt = publication.save_preview(
        session,
        principal,
        key,
        pins,
        {**plan.model_dump(), "skills": skills, **procedure},
        edit,
        target,
        {
            "version": installed.package.version,
            **({"editor": "workflow"} if blueprint.editor == "workflow" else {}),
            "input": body.input,
            "inputSchema": blueprint.inputSchema.model_dump(),
        },
    )
    return {**receipt, **reviewed, **({"template": template} if template else {})}
