"""Plugin inventory and digest-bound approval under the control-plane gate."""

from typing import Annotated

from app.account_setup.providers import providers as setup_providers
from app.api.util import copy_base_url
from app.auth import policy
from app.auth.principal import Principal, admin_now, current_principal, require_admin
from app.catalog.contributed import CatalogPackage
from app.catalog.contributed import packages as catalog_packages
from app.db import get_session, repo
from app.groups import registry
from app.plugins import controllers
from app.plugins.blueprints import Installed, packages, validate_activation
from app.plugins.recipes import discover, pin_key
from app.plugins.recovery import recovery_report
from app.plugins.tool_policy import PolicyPackage
from app.registry import service
from app.registry.settings import default_auth_provider
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict
from sqlmodel import Session

router = APIRouter(prefix="/settings/plugins")


def _installed_plugins():
    return [
        *discover(inventory=True),
        *packages(inventory=True),
        *catalog_packages(inventory=True),
        *setup_providers(inventory=True),
        *packages(PolicyPackage, inventory=True),
    ]


@router.get("", dependencies=[Depends(require_admin)])
def inventory(session: Annotated[Session, Depends(get_session)]):
    return [bundle.review(session) for bundle in _installed_plugins()]


@router.get("/recovery")
def recovery(
    session: Annotated[Session, Depends(get_session)],
    principal: Annotated[Principal, Depends(require_admin)],
):
    return recovery_report(session, inventory(session), principal)


class Approval(BaseModel):
    model_config = ConfigDict(extra="forbid")
    digest: str
    grants: list[str]


@router.put("/{namespace}/{name}/approval", status_code=204)
async def approve(
    request: Request,
    namespace: str,
    name: str,
    pin: Approval,
    session: Annotated[Session, Depends(get_session)],
    principal: Annotated[Principal, Depends(require_admin)],
):
    async with request.app.state.controllers.lock(f"{namespace}/{name}"):
        with service.config_write_lock():
            installed = _installed_plugins()
            key = pin_key(namespace, name)
            matches = [bundle for bundle in installed if bundle.pin_key == key]
            if not matches:
                raise HTTPException(404, "Package not found")
            if len(matches) > 1:
                raise HTTPException(409, f"Duplicate plugin ID: {namespace}/{name}")

            bundle = matches[0]
            expected = bundle.pin
            if pin.digest != expected["digest"] or sorted(pin.grants) != sorted(
                expected["grants"]
            ):
                raise HTTPException(
                    409, "Package or grants changed. Review the current inventory."
                )
            if isinstance(bundle, Installed):
                peers = [
                    p
                    for p in installed
                    if isinstance(p, Installed) and type(p.package) is type(bundle.package)
                ]
                validate_activation(bundle, peers, session)
            if isinstance(bundle, CatalogPackage):
                catalogs = [p for p in installed if isinstance(p, CatalogPackage)]
                bundle.validate_activation(catalogs, session)
            write_pin(session, principal, key, expected)


@router.delete("/{namespace}/{name}/approval", status_code=204)
async def disable(
    request: Request,
    namespace: str,
    name: str,
    session: Annotated[Session, Depends(get_session)],
    principal: Annotated[Principal, Depends(require_admin)],
):
    async with request.app.state.controllers.lock(f"{namespace}/{name}"):
        with service.config_write_lock():
            key = pin_key(namespace, name)
            if repo.setting_get(session, key) is not None:
                write_pin(session, principal, key, None)


def write_pin(session: Session, principal: Principal, key: str, value: dict | None):
    def guard(s):
        if not admin_now(s, principal):
            raise HTTPException(403, "Admin role required")

    changes = {key: value}
    identity = key.removeprefix("plugin.recipe:")
    row = controllers.read(session, identity)
    if row:
        row.update(routes={}, recipes={}, review="", status="pending", next=0,
                   message="Package approval changed. Verification required.")
        changes[controllers.PREFIX + identity] = row
    repo.setting_set_many(session, changes, guard=guard)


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
    for bundle in discover():
        if bundle.review(session)["enabled"]:
            recipe = bundle.recipe
            config = {recipe["urlField"]: url}
            if auth == "bearer":
                config[recipe["credentialField"]] = "<YOUR_TOKEN>"
            results.append(
                {"id": f"{recipe['namespace']}/{recipe['name']}", "config": config}
            )
    return results
