"""An authored revision keeps the owner's authoring input separate from published content."""

import secrets
import time
from typing import Annotated, Literal

from app.auth import policy
from app.auth.principal import Principal, current_principal, refresh
from app.db import get_session, repo
from app.lifecycle.store import record_change
from app.plugins import detached
from app.plugins.blueprints import (
    Blueprint,
    WireModel,
    approved_packages,
    catalog,
    package_pins,
)
from app.plugins.publication_cases import require_passes
from app.plugins.publication_skills import effective_tools, skill_changes
from app.plugins.workflow import Graph, editor_metadata, granted_steps
from app.registry import service
from app.util import new_id
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import Field as Limit
from sqlalchemy import JSON, Column
from sqlmodel import Field, Session, SQLModel, delete, select

router = APIRouter()
Database = Annotated[Session, Depends(get_session)]

ComponentName = Annotated[str, Limit(pattern=r"^[a-zA-Z][a-zA-Z0-9_-]{0,63}$")]
ResourceUri = Annotated[
    str,
    Limit(
        pattern=r"^[a-z][a-z0-9+.-]*://[a-zA-Z0-9.-]+(/[a-zA-Z0-9._~-]+)*$",
        max_length=512,
    ),
]
Content = Annotated[str, Limit(min_length=1, max_length=131072)]


class PublishedArtifact(WireModel):
    title: str = Limit(min_length=1, max_length=200)
    citation: str = Limit(min_length=1, max_length=1024)
    kind: Literal["source", "preview", "export"]


class WorkspaceTarget(WireModel):
    id: str = Limit(min_length=1, max_length=200)
    label: str = Limit(min_length=1, max_length=200)
    revision: str | None = Limit(default=None, min_length=1, max_length=128)


class Publication(WireModel):
    workflow: Graph | None = None
    pages: dict[ResourceUri, Content] = Limit(max_length=128)
    messages: dict[ComponentName, Content] = Limit(max_length=128)
    artifacts: dict[ResourceUri, PublishedArtifact] = Limit(
        default_factory=dict, max_length=128
    )
    workspace: WorkspaceTarget | None = None


class PublishedRevision(SQLModel, table=True):
    id: str = Field(primary_key=True)
    blueprint: str
    principal: str
    pins: dict = Field(sa_column=Column(JSON))
    expires: float
    title: str
    authoring: dict = Field(sa_column=Column(JSON))
    plan: dict = Field(sa_column=Column(JSON))
    target: dict | None = Field(default=None, sa_column=Column(JSON))
    edit: dict | None = Field(default=None, sa_column=Column(JSON))
    server_id: str | None = None


class ReadyPublication(SQLModel, table=True):
    server_id: str = Field(primary_key=True)
    owner_generation: int
    revision: str
    recovery_generation: int = 0


def recovery_generation(session, server):
    ready = session.get(ReadyPublication, server.id)
    return ready.recovery_generation if ready and ready.revision == server.command else 0


def edit_revision(session, server):
    # Returning to the exact last-ready binding must still invalidate open editors.
    if generation := recovery_generation(session, server):
        return f"{server.command}.{generation}"
    return server.command


def now():
    return time.time()


def caller_key(principal):
    return principal.user_id or ("admin:" + principal.name)


def require_restore_tool_bindings(plan, server):
    for skill in plan.get("skills", []):
        if effective_tools(skill["bindings"], server) != skill["bindings"]:
            raise HTTPException(409, f"Reviewed tool names changed for skill: {skill['name']}")


def save_preview(session, principal, key, pins, plan, edit, target, authoring):
    session.exec(
        delete(PublishedRevision).where(
            PublishedRevision.server_id.is_(None), PublishedRevision.expires <= now()
        )
    )
    caller = caller_key(principal)
    pending = session.exec(
        select(PublishedRevision.id)
        .where(
            PublishedRevision.server_id.is_(None), PublishedRevision.principal == caller
        )
        .limit(64)
    ).all()
    if len(pending) >= 64:
        raise HTTPException(429, "Too many pending previews")
    server = repo.get_server(session, edit["server_id"]) if edit else None
    skills = plan.get("skills", [])
    previous = server_revision(session, server) if server else None
    old_skills = previous.plan.get("skills", []) if previous else []
    changes = skill_changes(
        skills, old_skills, approved_packages(session) if old_skills else {}
    )
    if edit and changes:
        edit["skill_tools"] = effective_tools(plan["tools"], server)
    revision = PublishedRevision(
        id=secrets.token_urlsafe(18),
        blueprint=key,
        principal=caller,
        pins=pins,
        expires=now() + 600,
        title=plan["title"],
        plan=plan,
        authoring=authoring,
        edit=edit,
        target=target,
    )
    session.add(revision)
    session.commit()
    receipt = {
        **{
            k: v
            for k, v in plan.items()
            if k not in {"publication", "skills"} and v is not None
        },
        **({"skills": changes} if "skills" in plan or changes else {}),
        "preview_id": revision.id,
        "expires_at": revision.expires,
    }
    if plan.get("detached") is not None:
        return {**receipt, "execution": "detached"}
    if workspace := (plan.get("publication") or {}).get("workspace"):
        receipt["workspace"] = {
            "target": {
                **workspace,
                "revision": workspace.get("revision") or "unknown",
            },
            "execution": {"location": "gateway", "native_target": "unknown"},
        }
    return {
        **receipt,
        "execution": "plugin-backed",
        "version": authoring.get("version"),
        "pins": pins,
    }


def editable_server(session, principal, key, server_id, expected):
    server = policy.require_visible_server(
        principal, repo.get_server(session, server_id)
    )
    if (
        server.runner != "publication"
        or edit_revision(session, server) != expected
        or server.source != key
    ):
        raise HTTPException(409, "Server revision changed")
    return server


def require_target(session, principal, target):
    if target:
        source = policy.require_visible_server(
            principal, repo.get_server(session, target["id"])
        )
        if (
            source.owner_generation != target["generation"]
            or source.name != target["name"]
        ):
            raise HTTPException(409, "Preview source changed")


def missing_restore_grants(revision, approved):
    return sorted(
        key
        for key, pin in revision.pins.items()
        if key not in approved
        or not set(pin["grants"]) <= set(approved[key].package.requests)
    )


def unavailable_pins(pins, approved):
    return sorted(
        key for key, pin in pins.items()
        if key not in approved or approved[key].pin != pin
    )


def pins_are_current(pins, blueprint_pins, approved):
    # A publication may pin independent skill packs alongside its blueprint graph.
    return all(pins.get(key) == pin for key, pin in blueprint_pins.items()) and not (
        unavailable_pins(pins, approved)
    )


def require_restore_grants(revision, installed, approved):
    # Executable steps are dispatched only against the exact approved package graph.
    if revision.plan["publication"].get("workflow") is not None and not pins_are_current(
        revision.pins, package_pins(installed, approved), approved
    ):
        raise HTTPException(
            409, "Restore requires the workflow's pinned packages to be approved"
        )
    if installed.id not in revision.pins or missing_restore_grants(revision, approved):
        raise HTTPException(409, "Historical revision requires unavailable grants")


class CommitRequest(WireModel):
    preview_id: str


@router.post("/{namespace}/{name}/commit")
async def commit(
    namespace: str,
    name: str,
    body: CommitRequest,
    request: Request,
    session: Database,
    principal: Annotated[Principal, Depends(current_principal)],
):
    receipt, activate = await run_in_threadpool(
        commit_preview, f"{namespace}/{name}", body.preview_id, session, principal
    )
    if activate:
        request.app.state.supervisor.request_activation(receipt["id"])
    return receipt


def reviewed_preview(session, principal, key, preview_id):
    revision = session.get(PublishedRevision, preview_id)
    if (
        revision is None
        or revision.principal != caller_key(principal)
        or revision.blueprint != key
    ):
        raise HTTPException(404, "Preview unavailable")
    if revision.expires <= now():
        raise HTTPException(410, "Preview expired")
    approved = approved_packages(session)
    current = catalog(session, approved).get(revision.blueprint)
    expected = (revision.edit or {}).get("approval", revision.pins)
    if current is None or not pins_are_current(
        expected, package_pins(current[0], approved), approved
    ):
        raise HTTPException(409, "Blueprint approval changed")
    if (revision.edit or {}).get("restore"):
        require_restore_grants(revision, current[0], approved)
    require_target(session, principal, revision.target)
    return revision


def commit_preview(key, preview_id, session, principal):
    activate = False
    with service.config_write_lock():
        session.rollback()
        principal = refresh(session, principal)
        if principal is None:
            raise HTTPException(401, "Credential expired")
        revision = reviewed_preview(session, principal, key, preview_id)
        if revision.server_id is not None:
            server = policy.require_visible_server(principal, repo.get_server(session, revision.server_id))
            return {"id": server.id, "slug": server.slug, "revision": revision.id}, False
        if revision.edit:
            edit = revision.edit
            server = editable_server(
                session,
                principal,
                revision.blueprint,
                edit["server_id"],
                edit["revision"],
            )
            if server.owner_generation != edit["generation"]:
                raise HTTPException(409, "Server ownership changed")
            if edit.get("restore"):
                require_restore_tool_bindings(revision.plan, server)
            if (
                "skill_tools" in edit
                and effective_tools(edit["skill_tools"], server) != edit["skill_tools"]
            ):
                raise HTTPException(409, "Reviewed tool names changed")
            require_passes(session, server, revision)
            server.command = revision.id
            server.name = revision.title
            server.config_hash = service.compute_hash(server)
            activate = server.enabled
        elif revision.plan.get("detached") is not None:
            launch = detached.Launch.model_validate(revision.plan["detached"])
            server = detached.prepare(
                session, principal, launch, name=revision.title, source=f"blueprint:{revision.blueprint}"
            )
        else:
            server = service.published_server(
                session,
                server_id=new_id(),
                title=revision.title,
                owner_id=principal.user_id,
                blueprint=revision.blueprint,
                revision=revision.id,
            )

        revision.server_id = server.id
        session.add(revision)
        record_change(session, "config_saved", server)
        if revision.edit:
            repo.save_server(session, server)
        else:
            repo.create_server(session, server)
        return {"id": server.id, "slug": server.slug, "revision": revision.id}, activate


def server_revision(session, server):
    if server.runner != "publication":
        return None
    revision = session.get(PublishedRevision, server.command)
    if revision is None or revision.server_id != server.id:
        return None
    return revision


def missing_dependencies(session, server, revision, approved):
    if revision.plan["publication"].get("workflow") is None and (
        (revision.edit or {}).get("restore") or recovery_generation(session, server)
    ):
        return missing_restore_grants(revision, approved)
    return unavailable_pins(revision.pins, approved)


def require_dependencies(session, server, load_approved=None):
    if server.runner != "publication":
        return
    revision = server_revision(session, server)
    if revision is None:
        raise HTTPException(409, "Published runtime revision is unavailable")
    approved = load_approved() if load_approved is not None else approved_packages(session)
    missing = missing_dependencies(session, server, revision, approved)
    if missing:
        raise HTTPException(409, "Missing pinned dependencies: " + ", ".join(missing))


@router.get("/{namespace}/{name}/servers/{server_id}")
def definition(
    namespace: str,
    name: str,
    server_id: str,
    session: Database,
    principal: Annotated[Principal, Depends(current_principal)],
):
    server = policy.require_visible_server(
        principal, repo.get_server(session, server_id)
    )
    key = f"{namespace}/{name}"
    revision = server_revision(session, server)
    if revision is None or revision.blueprint != key:
        raise HTTPException(404, "Definition unavailable")
    approved = approved_packages(session)
    candidate = catalog(session, approved).get(key)
    metadata = (
        {"workflowSteps": []} if revision.authoring.get("editor") == "workflow" else {}
    )
    upgrade = None
    if candidate:
        installed, blueprint = candidate
        candidate_metadata = editor_metadata(blueprint, installed, approved)
        if metadata:
            metadata.update(candidate_metadata)
        if (
            "server.publish" in installed.package.requests
            and not pins_are_current(revision.pins, package_pins(installed, approved), approved)
        ):
            upgrade = {
                "id": key,
                "version": installed.package.version,
                "inputSchema": blueprint.inputSchema,
                **candidate_metadata,
            }
    graph = revision.plan["publication"].get("workflow") or []
    if graph:
        # One unavailable peer hides the entire blueprint from new creations. For
        # an existing owner, identify the individual saved steps still resolvable.
        pinned = {k: item for k, item in approved.items() if revision.pins.get(k) == item.pin}
        available = {
            step["id"]
            for item in pinned.values()
            for b in item.package.contributes
            if isinstance(b, Blueprint) and f"{item.package.id}/{b.id}" == key
            for step in granted_steps(b, item, pinned)
        }
        metadata["unavailable_steps"] = sorted({node["step"] for node in graph} - available)
    return {
        **revision.authoring,
        **metadata,
        "id": key,
        "revision": edit_revision(session, server),
        "binding_revision": revision.id,
        "pins": revision.pins,
        "upgrade": upgrade,
        "missing_dependencies": missing_dependencies(session, server, revision, approved),
    }


@router.get("/{namespace}/{name}/servers/{server_id}/revisions")
def revision_history(
    namespace: str,
    name: str,
    server_id: str,
    session: Database,
    principal: Annotated[Principal, Depends(current_principal)],
    offset: int = 0,
):
    server = policy.require_visible_server(
        principal, repo.get_server(session, server_id)
    )
    key = f"{namespace}/{name}"
    if server.runner != "publication" or server.source != key:
        raise HTTPException(404, "Definition unavailable")
    rows = session.exec(
        select(
            PublishedRevision.id,
            PublishedRevision.title,
            PublishedRevision.authoring["version"].as_string(),
        )
        .where(
            PublishedRevision.server_id == server_id, PublishedRevision.blueprint == key
        )
        .order_by(PublishedRevision.expires.desc(), PublishedRevision.id)
        .offset(max(0, offset))
        .limit(50)
    )
    current = edit_revision(session, server)
    return [
        {
            "revision": revision,
            "title": title,
            "version": version,
            "edit_revision": current if revision == server.command else None,
        }
        for revision, title, version in rows
    ]
