"""Stage an immutable preview on a separate, owner-scoped disposable Server."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException

from app.auth.principal import Principal, current_principal, refresh
from app.db import repo
from app.plugins import publication
from app.plugins.publication_cases import RehearsalEvidence
from app.registry import service
from app.util import new_id

router = APIRouter()
Caller = Annotated[Principal, Depends(current_principal)]


def candidate(session, principal, key, preview_id):
    principal = refresh(session, principal)
    if principal is None:
        raise HTTPException(401, "Credential expired")
    preview = publication.reviewed_preview(session, principal, key, preview_id)
    if preview.server_id or not preview.edit:
        raise HTTPException(409, "An open Server edit preview is required")
    edit = preview.edit
    server = publication.editable_server(
        session, principal, key, edit["server_id"], edit["revision"]
    )
    if server.owner_generation != edit["generation"]:
        raise HTTPException(409, "Server ownership changed")
    return preview, server


@router.post("/{namespace}/{name}/previews/{preview_id}/fixture")
def stage(
    namespace: str,
    name: str,
    preview_id: str,
    session: publication.Database,
    principal: Caller,
):
    with service.config_write_lock():
        session.rollback()
        preview, source = candidate(
            session, principal, f"{namespace}/{name}", preview_id
        )
        binding = preview.edit.get("fixture")
        if binding:
            fixture = repo.get_server(session, binding["id"])
            if (
                fixture
                and fixture.owner_id == source.owner_id
                and fixture.owner_generation == binding["generation"]
                and fixture.command == binding["revision"]
            ):
                return {"id": fixture.id, "slug": fixture.slug}

        revision_id = new_id()
        fixture = service.published_server(
            session,
            server_id=new_id(),
            title=f"Rehearsal {source.slug}",
            owner_id=source.owner_id,
            blueprint=preview.blueprint,
            revision=revision_id,
        )
        fixture.disabled_tools = source.disabled_tools
        fixture.tool_overrides = source.tool_overrides
        fixture.tool_policies = source.tool_policies
        fixture.config_hash = service.compute_hash(fixture)
        revision = publication.PublishedRevision(
            id=revision_id,
            server_id=fixture.id,
            blueprint=preview.blueprint,
            title=preview.title,
            pins=preview.pins,
            plan=preview.plan,
            target=preview.target,
            authoring=preview.authoring,
            principal=preview.principal,
            expires=preview.expires,
            edit={"restore": preview.edit["restore"]}
            if preview.edit.get("restore")
            else None,
        )
        preview.edit = {
            **preview.edit,
            "fixture": {
                "id": fixture.id,
                "revision": revision_id,
                "generation": fixture.owner_generation,
            },
        }
        session.add(revision)
        repo.create_server(session, fixture)
        return {"id": fixture.id, "slug": fixture.slug}


def begin(session, caller, source, case, preview_id):
    preview, owner = candidate(session, caller, source.source, preview_id)
    if owner.id != source.id:
        raise HTTPException(404, "Preview unavailable")
    binding = preview.edit.get("fixture", {})
    fixture = repo.get_server(session, binding["id"]) if binding else None
    if (
        not fixture
        or fixture.owner_id != source.owner_id
        or fixture.owner_generation != binding["generation"]
        or fixture.command != binding["revision"]
        or fixture.runner != "publication"
        or fixture.tool_policies != source.tool_policies
        or fixture.tool_overrides != source.tool_overrides
        or fixture.disabled_tools != source.disabled_tools
    ):
        raise HTTPException(409, "Stage the candidate fixture before rehearsing")
    attempt = new_id()
    session.merge(
        RehearsalEvidence(
            server_id=source.id,
            case_id=str(case.id),
            preview_id=preview_id,
            attempt=attempt,
            fixture_id=fixture.id,
            config_hash=source.config_hash,
        )
    )
    session.commit()
    session.refresh(fixture)
    return fixture, attempt
