"""An authored revision keeps the owner's authoring input separate from published content."""

import secrets
import time
from typing import Annotated, Literal

from app.auth import policy
from app.auth.principal import Principal, current_principal, refresh
from app.db import get_session, repo
from app.plugins import detached
from app.plugins.blueprints import WireModel, approved_packages, catalog
from app.plugins.publication_skills import effective_tools, skill_changes
from app.plugins.workflow import Graph, editor_metadata
from app.registry import service
from app.util import new_id
from fastapi import APIRouter, Depends, HTTPException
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


def now():
    return time.time()


def caller_key(principal):
    return principal.user_id or ("admin:" + principal.name)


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
    previous = session.get(PublishedRevision, edit["revision"]) if edit else None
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
        **({"skills": changes} if "skills" in plan else {}),
        "execution": "detached"
        if plan.get("detached") is not None
        else "plugin-backed",
        "preview_id": revision.id,
        "expires_at": revision.expires,
    }
    if workspace := (plan.get("publication") or {}).get("workspace"):
        receipt["workspace"] = {
            "target": {
                **workspace,
                "revision": workspace.get("revision") or "unknown",
            },
            "execution": {"location": "gateway", "native_target": "unknown"},
        }
    return receipt


def editable_server(session, principal, key, server_id, expected):
    server = policy.require_visible_server(
        principal, repo.get_server(session, server_id)
    )
    if (
        server.runner != "publication"
        or server.command != expected
        or server.source != key
    ):
        raise HTTPException(409, "Server revision changed")
    return server


class CommitRequest(WireModel):
    preview_id: str


@router.post("/{namespace}/{name}/commit")
def commit(
    namespace: str,
    name: str,
    body: CommitRequest,
    session: Database,
    principal: Annotated[Principal, Depends(current_principal)],
):
    with service.config_write_lock():
        session.rollback()
        principal = refresh(session, principal)
        if principal is None:
            raise HTTPException(401, "Credential expired")
        revision = session.get(PublishedRevision, body.preview_id)
        if (
            revision is None
            or revision.principal != caller_key(principal)
            or revision.blueprint != f"{namespace}/{name}"
        ):
            raise HTTPException(404, "Preview unavailable")
        if revision.expires <= now():
            raise HTTPException(410, "Preview expired")
        approved = approved_packages(session)
        current = catalog(session, approved).get(revision.blueprint)
        if current is None or any(
            key not in approved or approved[key].pin != pin
            for key, pin in revision.pins.items()
        ):
            raise HTTPException(409, "Blueprint approval changed")
        if revision.target:
            target = revision.target
            source = policy.require_visible_server(
                principal, repo.get_server(session, target["id"])
            )
            if (
                source.owner_generation != target["generation"]
                or source.name != target["name"]
            ):
                raise HTTPException(409, "Preview source changed")
        if revision.server_id is None and revision.edit:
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
            if (
                "skill_tools" in edit
                and effective_tools(edit["skill_tools"], server) != edit["skill_tools"]
            ):
                raise HTTPException(409, "Reviewed tool names changed")
            revision.server_id = server.id
            server.command = revision.id
            server.name = revision.title
            server.config_hash = service.compute_hash(server)
            session.add(revision)
            repo.save_server(session, server)
        elif revision.server_id is None and revision.plan.get("detached") is not None:
            launch = detached.Launch.model_validate(revision.plan["detached"])
            server = detached.prepare(
                session, principal, launch, name=revision.title, source=f"blueprint:{revision.blueprint}"
            )
            revision.server_id = server.id
            session.add(revision)
            repo.create_server(session, server)
        elif revision.server_id is None:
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
            repo.create_server(session, server)
        else:
            server = policy.require_visible_server(
                principal, repo.get_server(session, revision.server_id)
            )
        return {"id": server.id, "slug": server.slug, "revision": revision.id}


def server_revision(session, server):
    if server.runner != "publication":
        return None
    revision = session.get(PublishedRevision, server.command)
    if revision is None or revision.server_id != server.id:
        return None
    return revision


def missing_dependencies(revision, approved):
    return sorted(
        package_id for package_id, pin in revision.pins.items()
        if package_id not in approved or approved[package_id].pin != pin
    )


def require_dependencies(session, server):
    if server.runner != "publication":
        return
    revision = server_revision(session, server)
    if revision is None:
        raise HTTPException(409, "Published runtime revision is unavailable")
    missing = missing_dependencies(revision, approved_packages(session))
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
    metadata = {}
    approved = approved_packages(session)
    if revision.authoring.get("editor") == "workflow":
        selected = catalog(session, approved).get(key)
        metadata = (
            editor_metadata(selected[1], selected[0], approved)
            if selected
            else {"workflowSteps": []}
        )
    return {
        **revision.authoring,
        **metadata,
        "id": key,
        "revision": revision.id,
        "missing_dependencies": missing_dependencies(revision, approved),
    }
