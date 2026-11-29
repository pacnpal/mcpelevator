"""Owner-facing guided setup on the machine serving a local Server."""

import hashlib
import json
import os
import shlex
import shutil
import socket
from contextlib import contextmanager
from datetime import datetime
from typing import Annotated, Literal

from app.api.server_access import visible_server
from app.auth import policy
from app.auth.principal import Principal, current_principal, refresh
from app.config import get_settings
from app.db import get_session
from app.db.models import Server, utcnow
from app.registry import service
from app.runners.repo import checkout_dir
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlmodel import Session
from starlette.concurrency import run_in_threadpool

from .lifecycle import check_transfer, run_login, setup_action
from .providers import approved_provider
from .runtime import Desktop, profile_env, profile_for

router = APIRouter(prefix="/servers/{server_id}/account-setup")
Db = Annotated[Session, Depends(get_session)]
Caller = Annotated[Principal, Depends(current_principal)]


class SetupResult(BaseModel):
    state: Literal[
        "built",
        "signed-in",
        "sign-in-required",
        "verified",
        "starting",
        "disconnected",
        "runtime-login",
        "missing-display",
        "missing-browser",
        "vault-unavailable",
        "inconclusive",
    ]
    remedy: str | None = None


class VerifyObservation(BaseModel):
    observed_at: datetime
    machine_ref: str
    profile_ref: str


class VerifyResult(SetupResult):
    observation: VerifyObservation | None = None


MEMORY_HANDOFF = {
    "state": "runtime-login",
    "remedy": "Start the Server and complete its device code in the serving process. Restarting requires a new sign-in.",
}


OWNER_REQUIRED = (
    "Assign a named owner with local-runner permission in Edit Server, "
    "enable control-plane authentication, and sign in as that owner."
)


def visible_setup_server(server_id: str, session: Db, principal: Caller):
    server = visible_server(principal, session, server_id)
    if server.owner_id != principal.user_id:
        raise HTTPException(403, "Only the Server owner can set up its account.")
    policy.require_runner_allowed(principal, "command")
    return server


def owned_server(server_id: str, session: Db, principal: Caller):
    server = visible_setup_server(server_id, session, principal)
    if server.owner_id is None:
        raise HTTPException(409, OWNER_REQUIRED)
    return server


Owned = Annotated[Server, Depends(owned_server)]


@router.get("")
def describe(session: Db, server: Annotated[Server, Depends(visible_setup_server)]):
    item = approved_provider(session, server)
    if item:
        if server.owner_id is None:
            return {"state": "owner-required", "remedy": OWNER_REQUIRED}
        p = item.provider
        terminal = None
        if p.terminal:
            root = checkout_dir(get_settings().data_dir, server.id)
            args = [f"{key}={value}" for key, value in profile_env(server, p).items()]
            terminal = f"cd {shlex.quote(str(root))} && " + shlex.join(
                ["env", *args, *p.terminal]
            )
        commands = {"build": p.build}
        if p.storage == "memory":
            commands.update(
                start=shlex.join(p.runtime), disconnect="Stop the serving process"
            )
        else:
            commands.update(
                login=shlex.join(p.login),
                verify=shlex.join(p.verify),
                start=shlex.join(p.runtime),
                disconnect=shlex.join(p.logout),
            )
        return {
            "terminal": terminal,
            "state": "ready",
            "provider": f"{p.namespace}/{p.name}",
            "machine": socket.gethostname(),
            "profile": profile_for(server),
            "storage": p.storage,
            "login_method": p.login_method,
            "desktop_display": bool(os.getenv("DISPLAY") or os.getenv("WAYLAND_DISPLAY")),
            "dashboard_viewer": p.login_method == "browser" and all(
                shutil.which(tool) for tool in ("Xvfb", "import", "xdotool", "chromium")
            ),
            "commands": commands,
            "remedy": MEMORY_HANDOFF["remedy"] if p.storage == "memory" else None,
        }
    return {
        "state": "manual",
        "remedy": "Sign in on the Server machine using the serving OS account and the runtime profile.",
    }


def required_provider(session, server):
    item = approved_provider(session, server)
    if item is None:
        raise HTTPException(
            403, "An approved setup provider matching the pinned Server is required."
        )
    return item


# One control-plane event loop. Reserve before the first await and always
# release, including timeout, cancellation and subprocess-launch failure.
_active_profiles: set[str] = set()


@contextmanager
def reserve_profile(server):
    check_transfer(server.id)
    profile = profile_for(server)
    if profile in _active_profiles:
        raise HTTPException(
            409, "Another setup action is in progress for this profile."
        )
    _active_profiles.add(profile)
    try:
        yield
    finally:
        _active_profiles.discard(profile)


async def exclusive_server(server: Owned, session: Db, principal: Caller):
    server = current_owner(session, principal, server.id)
    with reserve_profile(server):
        async with setup_action(server.id):
            yield server


Exclusive = Annotated[Server, Depends(exclusive_server)]


def current_owner(session, principal, server_id):
    session.expire_all()
    fresh = refresh(session, principal)
    if fresh is None:
        raise HTTPException(401, "Sign in again.")
    return owned_server(server_id, session, fresh)


def require_disabled(server):
    if server.enabled:
        raise HTTPException(409, "Stop the Server before building its setup provider.")


def bind_for_build(session, principal, server_id):
    with service.config_write_lock():
        server = current_owner(session, principal, server_id)
        item = required_provider(session, server)
        require_disabled(server)
        env = {**(server.env or {}), **profile_env(server, item.provider)}
        server.account_profile_env = item.provider.profile_env
        session.flush()
        server = service.update_server(
            session, server_id, {"env": env}, editor_runs_code=True
        )
        return server, item


@router.post("/build", response_model=SetupResult, response_model_exclude_none=True)
async def build(request: Request, session: Db, principal: Caller, server: Exclusive):
    server, item = await run_in_threadpool(bind_for_build, session, principal, server.id)
    expected = binding(server, item)

    def authorize():
        require_disabled(recheck(session, server.id, principal, expected))

    async def build_checkout():
        authorize()
        await Desktop.for_server(server).build(server, item.provider)

    await request.app.state.supervisor.stop(
        server.id, authorized=authorize, while_stopped=build_checkout
    )
    return {"state": "built"}


async def prepared_desktop(server, provider):
    desktop = Desktop.for_server(server)
    if not desktop.profile_matches(server, provider):
        raise HTTPException(409, "Build the pinned checkout for this owner first.")
    code, sha, _ = await desktop.run(["git", "rev-parse", "HEAD"])
    if code or sha.strip() != provider.repo_ref or not desktop.built(server, provider):
        raise HTTPException(409, "Rebuild the pinned checkout before account setup.")
    return desktop


@router.post("/login", response_model=SetupResult, response_model_exclude_none=True)
async def login(session: Db, server: Exclusive):
    return await run_login(server.id, login_account(session, server))


async def login_account(session, server):
    provider = required_provider(session, server).provider
    desktop = await prepared_desktop(server, provider)
    if provider.storage == "memory":
        return MEMORY_HANDOFF
    code, _, err = await desktop.run(provider.login, timeout=600)
    if code:
        return failure(err)
    return {"state": "signed-in"}


@router.post("/verify", response_model=VerifyResult, response_model_exclude_none=True)
async def verify(session: Db, principal: Caller, server: Exclusive):
    item = required_provider(session, server)
    expected = binding(server, item)
    server_id = server.id
    session.close()
    desktop = await prepared_desktop(server, item.provider)
    recheck(session, server_id, principal, expected)
    session.close()
    result = await verify_account(desktop, item.provider)
    current = recheck(session, server_id, principal, expected)
    if item.provider.storage == "memory":
        return result
    machine = hashlib.sha256(socket.gethostname().encode()).hexdigest()[:16]
    return {
        **result,
        "observation": VerifyObservation(
            observed_at=utcnow(),
            machine_ref=f"machine-{machine}",
            profile_ref=profile_for(current),
        ),
    }


async def read_account_status(desktop, provider):
    code, out, err = await desktop.run(provider.verify)
    if not code:
        try:
            status = json.loads(out)
        except ValueError:
            status = None
        if isinstance(status, dict):
            return status, err
    return {}, err


async def verify_account(desktop, provider):
    if provider.storage == "memory":
        return MEMORY_HANDOFF
    status, err = await read_account_status(desktop, provider)
    if status.get("authenticated") is True and status.get("validated") is True:
        return {"state": "verified"}
    if status.get("authenticated") is False:
        return {
            "state": "sign-in-required",
            "remedy": "Sign in on the serving machine.",
        }
    return failure(err)


async def logout_account(desktop, provider):
    if provider.storage == "memory":
        return  # The supervisor has already stopped the only credential holder.
    code, _, _ = await desktop.run(provider.logout)
    if not code:
        status, _ = await read_account_status(desktop, provider)
        if status.get("authenticated") is False:
            return
    raise HTTPException(409, "The Server is stopped. Check its credential store and retry disconnect.")


def binding(server, item):
    return server.config_hash, profile_for(server), item.digest


def recheck(session, server_id, principal, expected):
    server = current_owner(session, principal, server_id)
    if binding(server, required_provider(session, server)) != expected:
        raise HTTPException(
            409, "Server or setup provider changed. Reopen account setup."
        )
    return server


def set_desired(session, server_id, principal, enabled, expected):
    with service.config_write_lock():
        server = recheck(session, server_id, principal, expected)
        if server.enabled == enabled:
            return False
        try:
            service.set_enabled(session, server_id, enabled)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return True


@router.post("/start", response_model=SetupResult, response_model_exclude_none=True)
async def start(request: Request, session: Db, principal: Caller, server: Exclusive):
    item = required_provider(session, server)
    expected = binding(server, item)
    provider = item.provider
    desktop = await prepared_desktop(server, provider)
    result = await verify_account(desktop, provider)
    if result["state"] not in ("verified", "runtime-login"):
        raise HTTPException(409, result["remedy"])
    changed = await run_in_threadpool(
        set_desired, session, server.id, principal, True, expected
    )
    if changed:
        request.app.state.supervisor.request_activation(server.id)
    else:
        request.app.state.supervisor.nudge()
    return {"state": "starting"}


@router.post(
    "/disconnect", response_model=SetupResult, response_model_exclude_none=True
)
async def disconnect(
    request: Request, session: Db, principal: Caller, server: Exclusive
):
    item = required_provider(session, server)
    expected = binding(server, item)
    provider = item.provider
    desktop = await prepared_desktop(server, provider)
    supervisor = request.app.state.supervisor
    await run_in_threadpool(set_desired, session, server.id, principal, False, expected)
    supervisor.cancel_activation_request(server.id)

    def authorize():
        recheck(session, server.id, principal, expected)

    async def logout():
        authorize()
        await logout_account(desktop, provider)

    await supervisor.stop(server.id, authorized=authorize, while_stopped=logout)
    return {
        "state": "disconnected",
        "remedy": "Disconnected on this machine. Upstream revocation is unconfirmed.",
    }


INCONCLUSIVE = {
    "state": "inconclusive",
    "remedy": "Check the upstream connection and verify again.",
}


def failure(error):
    text = error.lstrip().lower()
    if text.startswith("unable to reach giftful:"):
        return INCONCLUSIVE
    if "giftful rejected the saved session" in text:
        return {
            "state": "sign-in-required",
            "remedy": "Sign in on the serving machine.",
        }
    if text.startswith("couldn't access platform storage:") or any(
        tag in text
        for tag in (
            "keyring",
            "keychain",
            "secret service",
            "credential store",
            "stored giftful session has an unsupported or invalid format",
            "stored giftful session is not an object",
            "vault is locked",
            "interaction is not allowed",
        )
    ):
        return {
            "state": "vault-unavailable",
            "remedy": "Unlock or enable the OS credential vault for the serving OS account, then retry.",
        }
    if "no supported browser was found" in text:
        return {
            "state": "missing-browser",
            "remedy": "Install a supported Chromium browser on the serving machine.",
        }
    if (
        "missing x server" in text
        or "without having a xserver" in text
        or "cannot open display" in text
    ):
        return {
            "state": "missing-display",
            "remedy": "Use a desktop session on the serving machine or connect an authenticated desktop endpoint.",
        }
    return INCONCLUSIVE
