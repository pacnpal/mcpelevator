"""Administration of an approved controller, through the existing plugin API."""

from typing import Annotated
import secrets
import time
from urllib.parse import urlsplit
from uuid import uuid4

from app import sealed
from app.auth.principal import Principal, admin_now, require_admin
from app.db import get_engine, repo
from app.lifecycle.store import record_change
from app.plugins import controller_oauth
from app.plugins import controllers as engine
from app.plugins.controller_contract import Host, Key, Model, Short
from app.plugins.recipes import pin_key
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import Field
from sqlmodel import Session


class PrivateInputRoute(APIRoute):
    def get_route_handler(self):
        handle = super().get_route_handler()

        async def safe(request):
            try:
                return await handle(request)
            except RequestValidationError:
                raise HTTPException(422, "Invalid controller input") from None

        return safe


router = APIRouter(
    prefix="/settings/plugins/{namespace}/{name}/controller",
    route_class=PrivateInputRoute,
)
Admin = Annotated[Principal, Depends(require_admin)]
Value = Annotated[str, Field(max_length=4096)]


class Setup(Model):
    hostname: Host | None
    config: dict[Key, Value] = Field(max_length=32)
    credentials: dict[Key, Value] = Field(
        default_factory=dict, max_length=32, repr=False
    )
    targets: dict[Short, Key] = Field(max_length=256)
    revision: str = ""


def inspect(session, identity):
    _, definition = engine.installed(session, identity)
    row = engine.read(session, identity)
    return {
        "form": definition.model_dump(),
        "registry": engine.registry_view(session),
        **engine.public_status(row),
    }


@router.get("")
async def detail(namespace: str, name: str, admin: Admin):
    with Session(get_engine()) as session:
        return inspect(session, f"{namespace}/{name}")


@router.put("")
async def configure(
    namespace: str, name: str, setup: Setup, request: Request, admin: Admin
):
    identity = f"{namespace}/{name}"
    runtime = request.app.state.controllers
    async with runtime.lock(identity):
        with Session(get_engine()) as session:
            item, form = engine.installed(session, identity)
            row = engine.read(session, identity)
            if setup.revision != row.get("revision", ""):
                raise HTTPException(409, "Configuration changed. Reload before saving.")
            hosts = repo.setting_get(session, engine.HOSTS, {})
            if setup.hostname is None and setup.targets:
                raise HTTPException(422, "Choose a hostname before configuring endpoints")
            if (row.get("hostname") and row["hostname"] != setup.hostname) or hosts.get(
                setup.hostname, identity
            ) != identity:
                raise HTTPException(
                    409,
                    "Hostname is already reserved or differs from the installed binding",
                )
            fields = {f.key for f in form.fields if f.kind != "secret"}
            secrets = {f.key for f in form.fields if f.kind == "secret"}
            registry = engine.registry_view(session)
            if (
                not setup.config.keys() <= fields
                or not setup.credentials.keys() <= secrets
                or not setup.targets.keys() <= registry.keys()
                or not set(setup.targets.values()) <= form.modes.keys()
            ):
                raise HTTPException(422, "Unknown field, target or mode")
            bindings = dict(row.get("bindings", {}))
            for key, value in setup.credentials.items():
                if value and value != sealed.unseal(bindings.get(key)):
                    bindings[key] = sealed.seal(value)
            intent = {
                "hostname": setup.hostname, "config": setup.config, "targets": setup.targets,
                "generations": {k: registry[k]["generation"] for k in setup.targets},
                "bindings": bindings, "digest": item.digest,
            }
            changed = any(row.get(key) != value for key, value in intent.items())
            if not form.oauth or setup.credentials.get(form.oauth.binding):
                changed = changed or bool(row.get("oauthGrant"))
                row.pop("oauthGrant", None)
                row.pop("oauthDigest", None)
                row.pop("oauthRequired", None)
            row.update(
                **intent,
                choices={},
                routes={},
                recipes={},
                revision=uuid4().hex,
                review="",
                next=0,
                status="pending",
                message="Configuration saved",
                attempts=0,
            )
            if setup.hostname:
                hosts[setup.hostname] = identity
            if not admin_now(session, admin):
                raise HTTPException(403, "Admin role required")
            if changed:
                record_change(session, "config_saved")
            repo.setting_set_many(
                session, {engine.HOSTS: hosts, engine.PREFIX + identity: row}
            )
            runtime.hosts = hosts
            return inspect(session, identity)


class DraftOptions(Model):
    revision: Short
    config: dict[Key, Value] = Field(max_length=32)


@router.post("/discovery/options")
async def discover_options(namespace: str, name: str, draft: DraftOptions, request: Request, admin: Admin):
    identity = f"{namespace}/{name}"
    async with request.app.state.controllers.lock(identity):
        with Session(get_engine()) as session:
            _, form = engine.installed(session, identity)
            if draft.revision != engine.read(session, identity).get("revision"):
                raise HTTPException(409, "Connection changed. Reload before discovering options.")
            if not draft.config.keys() <= {f.key for f in form.fields if f.kind != "secret"}:
                raise HTTPException(422, "Unknown discovery field")
            if not admin_now(session, admin):
                raise HTTPException(403, "Admin role required")
        result = await engine.run(identity, action="discover", force=True, draft_config=draft.config)
        if result is None:
            raise HTTPException(409, "Connection changed during discovery")
        return JSONResponse(result, headers={"Cache-Control": "no-store"})


class Command(Model):
    approval: str = Field(default="", pattern=r"^(?:[a-f0-9]{64})?$")


@router.post("/{action}")
async def operate(
    namespace: str, name: str, action: str, cmd: Command, request: Request, admin: Admin
):
    identity = f"{namespace}/{name}"
    if action not in ("sync", "preview", "discover", "approve"):
        raise HTTPException(404, "Unknown operation")
    async with request.app.state.controllers.lock(identity):
        with Session(get_engine()) as session:
            engine.installed(session, identity)
            row = engine.read(session, identity)
            if not row:
                raise HTTPException(409, "Save setup first")
            if action == "approve" and (
                not cmd.approval or cmd.approval != row.get("review")
            ):
                raise HTTPException(409, "Preview changed. Review again.")
            if not admin_now(session, admin):
                raise HTTPException(403, "Admin role required")
        await engine.run(
            identity,
            action="sync" if action == "approve" else action,
            approval=cmd.approval if action == "approve" else "",
            force=True,
        )
        with Session(get_engine()) as session:
            return inspect(session, identity)


@router.post("/outputs/{key}")
async def take_output(
    namespace: str, name: str, key: str, request: Request, admin: Admin
):
    identity = f"{namespace}/{name}"
    async with request.app.state.controllers.lock(identity):
        with Session(get_engine()) as session:
            engine.installed(session, identity)
            row = engine.read(session, identity)
            value = sealed.unseal(row.get("outputs", {}).pop(key, None))
            if not value:
                raise HTTPException(404, "Output unavailable")
            if not admin_now(session, admin):
                raise HTTPException(403, "Admin role required")
            engine.store(session, identity, row)
            return JSONResponse({"value": value}, headers={"Cache-Control": "no-store"})


@router.delete("", status_code=204)
async def forget_configuration(
    namespace: str, name: str, request: Request, admin: Admin
):
    """Erase local bindings and checkpoints after disable. Keep old ingress closed."""
    identity = f"{namespace}/{name}"
    async with request.app.state.controllers.lock(identity):
        with Session(get_engine()) as session:
            if repo.setting_get(session, pin_key(namespace, name)):
                raise HTTPException(
                    409, "Disable the package before erasing its configuration"
                )
            if not admin_now(session, admin):
                raise HTTPException(403, "Admin role required")
            engine.store(session, identity, {})


class OAuthStart(Model):
    clientId: str = Field(min_length=1, max_length=256, pattern=r"^[A-Za-z0-9._~-]+$")
    optionalScopes: list[Short] = Field(default_factory=list, max_length=48)
    revision: Short


class OAuthFinish(Model):
    state: str = Field(min_length=32, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")
    code: str = Field(min_length=1, max_length=8192, repr=False)
    issuer: str | None = Field(default=None, max_length=512)


def oauth_setup(session, identity, admin):
    item, form = engine.installed(session, identity)
    row = engine.read(session, identity)
    if not form.oauth or "credentials.oauth" not in item.package.requests:
        raise HTTPException(403, "OAuth binding unavailable")
    if not row or row["digest"] != item.digest:
        raise HTTPException(409, "Review and save the current package first")
    if not admin_now(session, admin):
        raise HTTPException(403, "Admin role required")
    return row, form.oauth


@router.post("/oauth/start")
async def oauth_start(namespace: str, name: str, cmd: OAuthStart, request: Request, admin: Admin):
    identity = f"{namespace}/{name}"
    runtime = request.app.state.controllers
    async with runtime.lock(identity):
        with Session(get_engine()) as session:
            row, profile = oauth_setup(session, identity, admin)
            if row["revision"] != cmd.revision:
                raise HTTPException(409, "Configuration changed. Reload before connecting.")
            origin = request.headers.get("origin", "")
            if urlsplit(origin).netloc.lower() != request.headers.get("host", "").lower():
                raise HTTPException(400, "Start OAuth from the management dashboard origin")
            flow, url = controller_oauth.begin(profile, origin, cmd.clientId, cmd.optionalScopes, admin, row)
            runtime.pending_oauth[identity] = flow
            return JSONResponse({"url": url, "state": flow.state}, headers={"Cache-Control": "no-store"})


@router.post("/oauth/finish")
async def oauth_finish(namespace: str, name: str, cmd: OAuthFinish, request: Request, admin: Admin):
    identity = f"{namespace}/{name}"
    runtime = request.app.state.controllers
    async with runtime.lock(identity):
        with Session(get_engine()) as session:
            row, profile = oauth_setup(session, identity, admin)
            flow = runtime.pending_oauth.get(identity)
            if (not flow or not secrets.compare_digest(flow.state, cmd.state)
                    or flow.expires < time.monotonic() or flow.actor != admin
                    or (flow.revision, flow.digest) != (row["revision"], row["digest"])):
                raise HTTPException(409, "OAuth attempt expired or changed. Start again.")
            del runtime.pending_oauth[identity]
            if cmd.issuer is not None and cmd.issuer != profile.issuer:
                raise HTTPException(400, "Unexpected OAuth issuer")
        try:
            grant = await controller_oauth.exchange(profile.token, {
                "grant_type": "authorization_code", "client_id": flow.client_id,
                "redirect_uri": flow.redirect, "code": cmd.code, "code_verifier": flow.verifier,
            })
        except Exception:
            raise HTTPException(502, "Authorization failed. Check the registration, scopes and refresh grant, then reconnect.") from None
        with Session(get_engine()) as session:
            row, profile = oauth_setup(session, identity, admin)
            if (row["revision"], row["digest"]) != (flow.revision, flow.digest):
                raise HTTPException(409, "Configuration changed during authorization")
            controller_oauth.seal_grant(row, grant)
            row.pop("oauthRequired", None)
            row.get("bindings", {}).pop(profile.binding, None)
            row.update(routes={}, recipes={}, choices={}, review="", revision=uuid4().hex,
                       status="pending", message="Account OAuth connected", next=0, attempts=0)
            engine.store(session, identity, row)
            return JSONResponse({"connected": True}, headers={"Cache-Control": "no-store"})
