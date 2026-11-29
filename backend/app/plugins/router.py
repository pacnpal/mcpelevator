"""Plugin inventory and digest-bound approval under the control-plane gate."""

from typing import Annotated

from app.api.util import copy_base_url
from app.auth import policy
from app.auth.principal import Principal, admin_now, current_principal, require_admin
from app.catalog.contributed import CatalogPackage, packages as catalog_packages
from app.db import get_session, repo
from app.groups import registry
from app.plugins.blueprints import Installed, packages, validate_activation
from app.plugins.recipes import discover, pin_key
from app.registry import service
from app.registry.settings import default_auth_provider
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict
from sqlmodel import Session

router = APIRouter(prefix="/settings/plugins")


@router.get("", dependencies=[Depends(require_admin)])
def inventory(session: Annotated[Session, Depends(get_session)]):
    return [
        bundle.review(session)
        for bundle in [*discover(), *packages(), *catalog_packages()]
    ]


class Approval(BaseModel):
    model_config = ConfigDict(extra="forbid")
    digest: str
    grants: list[str]


@router.put("/{namespace}/{name}/approval", status_code=204)
def approve(
    namespace: str,
    name: str,
    pin: Approval,
    session: Annotated[Session, Depends(get_session)],
    principal: Annotated[Principal, Depends(require_admin)],
):
    with service.config_write_lock():
        installed = packages()
        catalogs = catalog_packages()
        for bundle in [*discover(), *installed, *catalogs]:
            if bundle.pin_key != pin_key(namespace, name):
                continue
            expected = bundle.pin
            if pin.digest != expected["digest"] or sorted(pin.grants) != sorted(
                expected["grants"]
            ):
                raise HTTPException(
                    409, "Package or grants changed. Review the current inventory."
                )
            if isinstance(bundle, Installed):
                validate_activation(bundle, installed, session)
            if isinstance(bundle, CatalogPackage):
                bundle.validate_activation(catalogs, session)
            write_pin(session, principal, bundle.pin_key, expected)
            return
        raise HTTPException(404, "Package not found")


@router.delete("/{namespace}/{name}/approval", status_code=204)
def disable(
    namespace: str,
    name: str,
    session: Annotated[Session, Depends(get_session)],
    principal: Annotated[Principal, Depends(require_admin)],
):
    with service.config_write_lock():
        key = pin_key(namespace, name)
        if repo.setting_get(session, key) is not None:
            write_pin(session, principal, key, None)


def write_pin(session: Session, principal: Principal, key: str, value: dict | None):
    def guard(s):
        if not admin_now(s, principal):
            raise HTTPException(403, "Admin role required")

    repo.setting_set_many(session, {key: value}, guard=guard)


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
