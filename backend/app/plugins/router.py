"""Plugin inventory and digest-bound approval under the control-plane gate."""

from typing import Annotated

from app.api.util import copy_base_url
from app.auth import policy
from app.auth.principal import Principal, current_principal, require_admin
from app.db import get_session, repo
from app.groups import registry
from app.plugins import managed, registry_routes
from app.plugins.inventory import check_approval, installed, save
from app.plugins.recipes import discover, pin_key
from app.plugins.recovery import recovery_report
from app.registry import service
from app.registry.settings import default_auth_provider
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict
from sqlmodel import Session
from starlette.concurrency import run_in_threadpool

router = APIRouter(prefix="/settings/plugins")


router.include_router(registry_routes.router)


@router.get("", dependencies=[Depends(require_admin)])
def inventory(session: Annotated[Session, Depends(get_session)]):
    return [bundle.review(session) for bundle in installed(session)]


@router.get("/recovery")
def recovery(
    session: Annotated[Session, Depends(get_session)],
    principal: Annotated[Principal, Depends(require_admin)],
):
    peers = installed(session)
    report = recovery_report(session, [p.review(session) for p in peers], principal)
    selected = repo.setting_get(session, managed.ACTIVE, {})
    report["managed"] = [
        {
            **item,
            "id": identity,
            "selected": selected.get(identity),
            "mount_conflict": managed.mount_conflict(identity),
            "dependents": managed.dependents(session, identity, peers),
        }
        for identity, item in managed.state(session).items()
    ]
    if report["managed"]:
        registry_routes.release_notices(session, report["managed"])
    report["withdrawals"] = repo.setting_get(session, managed.WITHDRAWN, {})
    return report


class Approval(BaseModel):
    model_config = ConfigDict(extra="forbid")
    digest: str
    grants: list[str]
    revision: int | None = None


@router.put("/{namespace}/{name}/approval", status_code=204)
async def approve(
    request: Request,
    namespace: str,
    name: str,
    pin: Approval,
    session: Annotated[Session, Depends(get_session)],
    principal: Annotated[Principal, Depends(require_admin)],
):
    def commit_approval():
        with service.config_write_lock():
            session.expire_all()
            peers = installed(session)
            identity = f"{namespace}/{name}"
            item = managed.state(session).get(identity)
            if item:
                return managed.approve(session, principal, identity, pin, item, peers)
            key = pin_key(namespace, name)
            matches = [bundle for bundle in peers if bundle.pin_key == key]
            if not matches:
                raise HTTPException(404, "Package not found")
            if len(matches) > 1:
                raise HTTPException(409, f"Duplicate plugin ID: {namespace}/{name}")

            bundle = matches[0]
            check_approval(bundle, peers, pin, session)
            save(session, principal, {key: bundle.pin})

    async with request.app.state.controllers.lock(f"{namespace}/{name}"):
        return await run_in_threadpool(commit_approval)


@router.delete("/{namespace}/{name}/approval", status_code=204)
async def disable(
    request: Request,
    namespace: str,
    name: str,
    session: Annotated[Session, Depends(get_session)],
    principal: Annotated[Principal, Depends(require_admin)],
):
    def commit_disable():
        with service.config_write_lock():
            session.expire_all()
            managed.disable(session, principal, f"{namespace}/{name}")

    async with request.app.state.controllers.lock(f"{namespace}/{name}"):
        await run_in_threadpool(commit_disable)


@router.delete("/{namespace}/{name}/managed", status_code=204)
async def remove(
    request: Request,
    namespace: str,
    name: str,
    revision: int,
    session: registry_routes.Database,
    principal: registry_routes.Admin,
):
    def commit_removal():
        with service.config_write_lock():
            session.expire_all()
            identity = f"{namespace}/{name}"
            report = recovery(session, principal)
            bindings = next(
                (row["servers"] for row in report["packages"] if row["id"] == identity), []
            )
            managed.remove(session, principal, identity, revision, bindings)

    async with request.app.state.controllers.lock(f"{namespace}/{name}"):
        await run_in_threadpool(commit_removal)


@router.get("/recipes")
def recipes(
    target: str,
    request: Request,
    session: Annotated[Session, Depends(get_session)],
    principal: Annotated[Principal, Depends(current_principal)],
):
    base = copy_base_url(request)
    if target.startswith("group:"):
        if not principal.is_admin:
            raise HTTPException(403, "Admin role required")
        name = target.removeprefix("group:")
        if not registry.exists(session, name):
            raise HTTPException(404, "Group not found")
        url = f"{base}/g/{name}/mcp"
        auth = default_auth_provider(session)
    else:
        server = policy.require_visible_server(
            principal, repo.get_server(session, target)
        )
        if not server.mcp_http:
            return []
        url = f"{base}/s/{server.slug}/mcp"
        auth = server.auth_provider
        if auth == "inherit":
            auth = default_auth_provider(session)
    results = []
    for bundle in discover(session=session):
        if bundle.review(session)["enabled"]:
            recipe = bundle.recipe
            config = {recipe["urlField"]: url}
            if auth == "bearer":
                config[recipe["credentialField"]] = "<YOUR_TOKEN>"
            results.append(
                {"id": f"{recipe['namespace']}/{recipe['name']}", "config": config}
            )
    return results
