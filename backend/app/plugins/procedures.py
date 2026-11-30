"""Portable notebook procedures bind reviewed workflow output to a fresh cell edit."""

from typing import Annotated

from app.auth import policy
from app.db import repo
from app.plugins import changes, publication, workflow
from app.plugins.blueprints import WireModel, approved_packages, catalog
from app.plugins.notebook_comparison import Comparison
from app.plugins.worker import dispatch
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import Field, field_validator

router = APIRouter()


class SelectedStep(WireModel):
    step: str = Field(pattern=r"^[a-z][a-z0-9.-]*/[a-z][a-z0-9-]*$", max_length=161)


class ProcedureInput(WireModel):
    input_name: str = Field(default="text", pattern=r"^[a-zA-Z][a-zA-Z0-9_]{0,63}$")
    title: str = Field(min_length=1, max_length=200)
    steps: list[SelectedStep] = Field(min_length=1, max_length=8)
    comparison: list[Comparison] = Field(default_factory=list, max_length=1)

    @field_validator("input_name")
    @classmethod
    def distinct_input(cls, value):
        if value in changes.Target.model_fields:
            raise ValueError("The promoted name is already a notebook target field")
        return value


class StepTrial(WireModel):
    target: str = Field(min_length=1, max_length=256)
    step: str = Field(min_length=1, max_length=161)
    value: Annotated[str, Field(max_length=32768)] | int | bool


@router.post("/{namespace}/{name}/try-step")
async def try_step(
    namespace: str,
    name: str,
    body: StepTrial,
    session: changes.Database,
    principal: changes.Caller,
    response: Response,
):
    response.headers["Cache-Control"] = "no-store"
    approved = approved_packages(session)
    entry = catalog(session, approved).get(f"{namespace}/{name}")
    if entry is None or not entry[1].notebookProvider:
        raise HTTPException(404, "Notebook procedure unavailable")
    builder, blueprint = entry
    adapter = blueprint.notebookProvider.split("/")
    changes.binding(session, principal, *adapter, body.target)
    provider, step = workflow.granted_step(
        body.step, builder, workflow.providers(builder, approved, blueprint)
    )
    try:
        value = workflow.scalar(step.input, body.value)
    except ValueError:
        raise HTTPException(422, f"Expected bounded {step.input} input") from None
    try:
        value = await dispatch(
            provider.package.worker,
            body.step,
            {"value": value, "prefix": ""},
            {},
            None,
            (),
            validate=lambda value: workflow.scalar(step.output, value),
            method="workflow.invoke",
        )
    except (ValueError, KeyError, OSError, RecursionError):
        raise HTTPException(502, "Notebook step failed") from None
    return {"value": value, "selection": {"step": body.step}}


def review_contract(provider, target, selected, pins, catalog, workflow, input_name):
    if target is None:
        raise HTTPException(422, "Choose a notebook workspace")
    adapter = catalog.get(provider)
    if (
        adapter is None
        or adapter[0].id not in selected.package.requires
        or "workspace.change" not in adapter[0].package.requests
    ):
        raise HTTPException(409, "Approved notebook provider required")
    leaves = {node["id"] for node in workflow} - {node["source"] for node in workflow}
    if len(leaves) != 1 or workflow[-1]["output"] != "string":
        raise HTTPException(422, "Choose a single text output for cell review")
    return {
        "workspace": {"id": target["id"], "name": target["name"], "provider": provider},
        **({"input_name": input_name} if input_name != "text" else {}),
        "inputs": dict.fromkeys(
            (input_name, "document", "execution_target", "cell"), "string"
        ),
        "output": {"source": leaves.pop(), "field": "replacement"},
        "view": "notebook-edit-review",
        "grants": sorted({grant for pin in pins.values() for grant in pin["grants"]}),
    }


def review_tool(run, server_id, revision, input_name):
    from app.plugins.changes import Identifier

    async def prepare(
        text: Annotated[str, Field(alias=input_name)],
        document: Identifier,
        execution_target: Identifier,
        cell: Identifier,
    ) -> dict:
        """Prepare a cell replacement. POST the edit to the review path as its owner."""
        return {
            "review_path": f"/api/blueprints/procedures/{server_id}/{revision}/review",
            "edit": {
                "document": document,
                "execution_target": execution_target,
                "cell": cell,
                "replacement": await run(text),
            },
        }

    return prepare


def review_binding(server_id, revision_id, session, principal):
    server = policy.require_visible_server(
        principal, repo.get_server(session, server_id)
    )
    revision = publication.server_revision(session, server)
    if (
        revision is None
        or revision.id != revision_id
        or not revision.plan.get("procedure")
    ):
        raise HTTPException(409, "Notebook procedure revision unavailable")
    publication.require_dependencies(session, server)
    target = revision.target
    source = policy.require_visible_server(
        principal, repo.get_server(session, target["id"])
    )
    if source.owner_generation != target["generation"]:
        raise HTTPException(409, "Notebook workspace ownership changed")
    provider = revision.plan["procedure"]["workspace"]["provider"]
    return provider, source.id


@router.post("/procedures/{server_id}/{revision_id}/review")
async def request_review(
    server_id: str,
    revision_id: str,
    body: changes.Edit,
    session: changes.Database,
    principal: changes.Caller,
    response: Response,
):
    response.headers["Cache-Control"] = "no-store"
    provider, source_id = review_binding(server_id, revision_id, session, principal)
    return await changes.preview(*provider.split("/"), source_id, body, session, principal)


@router.post("/procedures/{server_id}/{revision_id}/inspect")
async def inspect_procedure_target(
    server_id: str, revision_id: str, body: changes.Target,
    session: changes.Database, principal: changes.Caller, request: Request, response: Response,
):
    provider, source_id = review_binding(server_id, revision_id, session, principal)
    report = await changes.inspect(*provider.split("/"), source_id, body, session, principal, request, response)
    caller = changes.inspection_caller(session, principal)
    if review_binding(server_id, revision_id, session, caller) != (provider, source_id):
        raise HTTPException(409, "Notebook workspace binding changed")
    return report
