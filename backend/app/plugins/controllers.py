"""Persistent desired state for digest-approved, operator-installed controllers."""

import asyncio
import hashlib
import json
import logging
import time
from uuid import uuid4

from app import sealed
from app.config import get_settings
from app.db import get_engine, repo
from app.db.models import Server
from app.plugins.recipes import pin_key
from app.plugins.mount import ACTIVE, mounted_digest
from app.groups import registry
from app.plugins.blueprints import packages
from app.plugins import controller_oauth
from app.plugins.controller_contract import Controller, Outcome
from app.plugins.worker import capacity, invoke
from fastapi import HTTPException
from sqlmodel import Session, select

HOSTS = "controller.hostnames"
PREFIX = "controller.installation:"
BOOT = uuid4().hex


def installed(session, identity):
    matches = [p for p in packages(session=session) if p.id == identity]
    if len(matches) != 1 or not matches[0].review(session)["enabled"]:
        raise HTTPException(409, "Controller unavailable or awaiting package approval")
    item = matches[0]
    if not item.package.contributes or not isinstance(
        item.package.contributes[0], Controller
    ):
        raise HTTPException(404, "Unknown controller")
    return item, item.package.contributes[0]


def registry_view(session):
    generations = repo.setting_get(session, "group.generations", {})
    rows = session.exec(select(Server.id, Server.name, Server.slug, Server.created_at,
                               Server.owner_generation).where(Server.mcp_http))
    result = {sid: {"name": name, "path": f"/s/{slug}/mcp",
                    "generation": f"{created.isoformat()}/{generation}"}
              for sid, name, slug, created, generation in rows}
    for name, members in registry.read(session).items():
        gen = generations.get(name, "legacy")
        result[f"group:{name}:{gen}"] = {
            "name": name,
            "path": f"/g/{name}/mcp",
            "generation": gen,
            "membership": signature(members),
        }
    return result


def signature(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def read(session, identity):
    return repo.setting_get(session, PREFIX + identity, {})


def lease_valid(session, identity, row):
    if get_settings().plugin_recovery or row.get("boot") != BOOT or time.time() > row.get("expires", 0):
        return False
    pin = repo.setting_get(session, pin_key(*identity.split("/")))
    return (pin == row.get("pin") and pin is not None and
            mounted_digest(identity, repo.setting_get(session, ACTIVE, {})) == pin["digest"] == row.get("digest"))


def open_state(row):
    if not row.get("sealedState"):
        return {}
    return json.loads(sealed.unseal(row["sealedState"]))


def public_status(row):
    names = (
        "hostname",
        "config",
        "targets",
        "status",
        "message",
        "review",
        "recipes",
        "preview",
        "choices",
        "next",
        "verified",
        "attempts",
        "revision",
    )
    return {
        **{key: row[key] for key in names if key in row},
        "oauthConnected": bool(row.get("oauthGrant")) and row.get("oauthDigest") == row.get("digest"),
        "bound": sorted(row.get("bindings", {})),
        "outputs": sorted(row.get("outputs", {})),
    }


def store(session, identity, row):
    repo.setting_set_many(session, {PREFIX + identity: row})


def retry(row, message):
    attempts = min(row.get("attempts", 0) + 1, 8)
    row.update(
        status="retry",
        message=message,
        routes={},
        review="",
        recipes={},
        attempts=attempts,
        next=time.time() + min(300, 2**attempts),
    )


def validated_routes(outcome, targets, registry):
    routes = {}
    for endpoint in outcome.endpoints:
        target = registry.get(endpoint.target)
        if not target or endpoint.target not in targets:
            raise ValueError("Unknown target")
        if endpoint.path in routes or not endpoint.path.endswith(target["path"]):
            raise ValueError("Invalid alias")
        if (
            endpoint.path.split("/")[1] in ("api", "s", "g")
            and endpoint.path != target["path"]
        ):
            raise ValueError("Reserved alias")
        routes[endpoint.path] = {
            **endpoint.model_dump(),
            "canonical": target["path"], "generation": target["generation"],
        }
    return routes


def visible_strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        yield from value.keys()
        for child in value.values():
            yield from visible_strings(child)
    elif isinstance(value, list):
        for child in value:
            yield from visible_strings(child)


async def dispatch(item, params, *, before_write=None):
    with capacity(item.id):
        return await invoke(
            item.package.worker,
            "exposure.reconcile@1",
            params,
            Outcome.model_validate,
            request_id="controller",
            deadline=90,
            feature="exposure.continuation@1" if "continuation" in params else "exposure.controller@1",
            before_write=before_write,
        )


async def run(identity, *, action="sync", approval="", force=False, draft_config=None):
    """One bounded pass. A generation check makes late worker results unusable."""
    with Session(get_engine()) as session:
        row = read(session, identity)
        if not row:
            if force:
                raise HTTPException(409, "Save setup first")
            return
        item, contribution = installed(session, identity)
        if row.get("digest") != item.digest:
            raise HTTPException(
                409, "Review and save configuration for this package version"
            )
        if not row.get("hostname") and action != "discover":
            if force:
                raise HTTPException(409, "Configure a hostname before reconciling")
            return
        view = registry_view(session)
        version = signature(view)
        now = time.time()
        if (
            not force
            and row.get("boot") == BOOT
            and row.get("registry") == version
            and now < row.get("next", 0)
        ):
            return
        revision = row["revision"]
        # Keep a valid lease during read-only inspection. Any drift closes the
        # routes before the next (mutating) pass. Expiry is enforced per request.
        probe = (
            action == "sync"
            and row.get("status") == "ready"
            and not approval
            and row.get("registry") == version
            and row.get("boot") == BOOT
        )
        if action == "sync" and not probe:
            row.update(
                routes={}, recipes={}, status="checking", registry=version, boot=BOOT
            )
            store(session, identity, row)
    try:
        params = dict(
            action="preview" if probe else action,
            hostname=row["hostname"] or "",
            config=row["config"] if draft_config is None else draft_config,
            targets={
                k: v
                for k, v in row["targets"].items()
                if k in view and row["generations"].get(k) == view[k]["generation"]
            },
            registry=view,
            state=open_state(row),
            approval=approval,
            credentials=sealed.unseal_env(row["bindings"])
            if "credentials.bind" in item.package.requests
            else {},
        )
        stamp = [revision, item.digest, version]
        pending = row.get("pendingDispatch")
        if contribution.continuationVersion == 1:
            params["continuation"] = ""
            if pending and params["action"] == "sync":
                if pending["stamp"] == stamp:
                    params["continuation"] = sealed.unseal(pending["sealed"])
                else:
                    row.pop("pendingDispatch")
        if row.get("oauthRequired"):
            raise controller_oauth.ReconnectRequired
        if row.get("oauthGrant"):
            if not contribution.oauth:
                raise controller_oauth.ReconnectRequired
            previous = row["oauthGrant"]
            token = await controller_oauth.access_token(row, contribution.oauth)
            with Session(get_engine()) as session:
                current, _ = installed(session, identity)
                if current.digest != item.digest or read(session, identity).get("revision") != revision:
                    return
                if previous != row["oauthGrant"]:
                    # Commit rotated tokens before any worker call, including preview or discovery.
                    store(session, identity, row)
            params["credentials"][contribution.oauth.binding] = token
        if params.get("continuation"):
            def consume():
                # The worker has negotiated the capability. Commit the claim
                # immediately before writing its request to stdio.
                with Session(get_engine()) as session:
                    current, _ = installed(session, identity)
                    stored = read(session, identity)
                    if (stored.get("pendingDispatch") != pending
                            or [stored["revision"], current.digest, signature(registry_view(session))] != stamp):
                        raise ValueError("Prepared operation changed")
                    stored.pop("pendingDispatch")
                    store(session, identity, stored)
                    row.pop("pendingDispatch")

            outcome = await dispatch(item, params, before_write=consume)
        else:
            outcome = await dispatch(item, params)
        if outcome.continuation and (contribution.continuationVersion != 1
                                     or params["action"] != "sync" or outcome.status != "progress"):
            raise ValueError("Invalid continuation")
        if outcome.outputs and "credentials.bind" not in item.package.requests:
            raise ValueError("Missing credentials grant")
        routes = validated_routes(outcome, params["targets"], view)
        if "principals.match" not in item.package.requests and any(
            e.assertion and e.assertion.userClaim for e in outcome.endpoints
        ):
            raise ValueError("Missing principal mapping grant")
        visible = [outcome.message, outcome.review, outcome.recipes, outcome.choices, outcome.preview]
        secrets = {s for s in (*params["credentials"].values(), *outcome.outputs.values(),
                               params.get("continuation"), outcome.continuation) if s}
        if secrets and any(s in text for text in visible_strings(visible) for s in secrets):
            raise ValueError("Sensitive output")
        if params["action"] in {"discover", "preview"} and (
            outcome.outputs or outcome.state != params["state"]
        ):
            raise ValueError("Read-only operation returned changes")
        if draft_config is not None:
            with Session(get_engine()) as session:
                current, _ = installed(session, identity)
                if current.digest != item.digest or read(session, identity).get("revision") != revision:
                    return
            return {"choices": outcome.choices, "message": outcome.message, "status": outcome.status}
        if params["action"] == "sync":
            row.update(
                sealedState=sealed.seal(json.dumps(outcome.state)),
                outputs={
                    **row.get("outputs", {}),
                    **{k: sealed.seal(v) for k, v in outcome.outputs.items()},
                },
            )
            if outcome.continuation:
                row["pendingDispatch"] = {"stamp": stamp, "sealed": sealed.seal(outcome.continuation)}
        if (probe or action == "preview") and outcome.status != "ready":
            row.update(routes={}, recipes={}, status=outcome.status, next=0)
        row["preview"] = outcome.preview
        if action in {"preview", "discover"}:
            row.update(
                message=outcome.message,
                review=outcome.review,
                choices=outcome.choices or row.get("choices", {}),
            )
        elif outcome.status == "retry":
            retry(row, outcome.message)
        else:
            delay = 0 if outcome.status == "progress" else contribution.interval
            row.update(
                status=outcome.status,
                message=outcome.message,
                review=outcome.review,
                choices=outcome.choices or row.get("choices", {}),
                attempts=0,
                next=time.time() + delay,
            )
            if outcome.status == "ready" and action == "sync":
                row.update(verified=time.time(), expires=time.time()+contribution.interval+10, pin=item.pin)
                if not probe:
                    row.update(routes=routes, recipes=outcome.recipes)
    except controller_oauth.ReconnectRequired:
        row.update(status="blocked", message="Reconnect account OAuth to resume synchronization.",
                   oauthGrant=None, routes={}, recipes={}, review="", next=time.time() + contribution.interval)
        row["oauthRequired"] = True
    except Exception:  # noqa: BLE001 - worker exceptions may contain credentials
        if draft_config is not None:
            return {"choices": {}, "status": "retry", "message": "Discovery failed. Check connectivity and credential access."}
        retry(
            row,
            "Controller call failed. Check connectivity, package compatibility and credential bindings.",
        )
    with Session(get_engine()) as session:
        if read(session, identity).get("revision") != revision:
            return
        # Files may have changed or approval may have been revoked during the call.
        current, _ = installed(session, identity)
        if current.digest != item.digest:
            return
        store(session, identity, row)
        if draft_config is not None:
            return {"choices": {}, "status": row["status"], "message": row["message"]}


class ControllerRuntime:
    def __init__(self):
        self.pending_oauth = {}
        self.locks = {}
        self.hosts = {}

    def lock(self, identity):
        return self.locks.setdefault(identity, asyncio.Lock())

    async def pass_once(self, identity):
        try:
            async with self.lock(identity):
                await run(identity)
        except HTTPException:
            pass  # Disabled, missing, or awaiting upgrade review.
        except Exception:  # noqa: BLE001 - isolate each installed worker
            logging.getLogger(__name__).warning("Controller scheduling failed")

    async def poll(self):
        tasks = {}
        try:
            async with asyncio.TaskGroup() as group:
                while True:
                    for identity in set(self.hosts.values()):
                        if identity not in tasks or tasks[identity].done():
                            tasks[identity] = group.create_task(
                                self.pass_once(identity)
                            )
                    await asyncio.sleep(2)
        finally:
            tasks.clear()
