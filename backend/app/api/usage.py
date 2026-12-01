"""Instance-wide usage: the dashboard's read model.

Per-server usage lives with the other ``/servers/{id}`` routes; this is the view
ACROSS servers, so it gets its own router. Visibility is the policy module's
call, exactly as everywhere else: an admin sees every server, a member sees the
ones they own, and a member's totals are the sum over those alone — never a
whole-instance number leaked through an aggregate.
"""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from datetime import timedelta
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    field_validator,
    model_validator,
)
from sqlalchemy import select
from sqlmodel import Session

from app import sealed, usage
from app.api.schemas import InstanceUsage
from app.auth import policy
from app.auth import principal as principal_mod
from app.auth.principal import Principal, current_principal, require_admin
from app.db import get_engine, repo
from app.db.models import Setting
from app.lifecycle.activity import hourly_unhealthy_onsets
from app.outcomes import recent, store
from app.usage import exporter


@asynccontextmanager
async def _lifespan(app):
    async with store.lifespan(app), exporter.lifespan(app):
        yield


router = APIRouter(lifespan=_lifespan)


class ExportUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = Field(min_length=1, max_length=2048)
    bearer_token: SecretStr | None = Field(default=None, max_length=4096)

    @field_validator("url")
    @classmethod
    def valid_destination(cls, value: str) -> str:
        parsed = urlsplit(value)
        try:
            parsed.port
        except ValueError as exc:
            raise ValueError("destination URL has an invalid port") from exc
        if (
            parsed.scheme not in ("http", "https")
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError(
                "destination must be an HTTP(S) URL without embedded credentials or query data"
            )
        return value

    @model_validator(mode="after")
    def protect_bearer_token(self):
        if (
            self.bearer_token
            and self.bearer_token.get_secret_value()
            and urlsplit(self.url).scheme != "https"
        ):
            raise ValueError("bearer credentials require an HTTPS destination")
        return self


@router.get("/usage/export")
def get_usage_export(
    response: Response,
    principal: Principal = Depends(current_principal),
):
    with Session(get_engine()) as session:
        fresh = principal_mod.refresh(session, principal)
        if fresh is None:
            raise HTTPException(401, "control-plane auth required")
        if not fresh.is_admin:
            raise HTTPException(403, "admin role required")
        url = repo.setting_get(session, "usage_export_url")
        token = repo.setting_get(session, "usage_export_token")
    response.headers["Cache-Control"] = "no-store"
    return {"url": url, "has_bearer": bool(token), **exporter.status()}


@router.put("/usage/export")
def put_usage_export(
    payload: ExportUpdate,
    principal: Principal = Depends(require_admin),
):
    with Session(get_engine()) as session:
        fresh = principal_mod.refresh(session, principal)
        if fresh is None or not fresh.is_admin:
            raise HTTPException(403, "admin role required")
        existing = {
            key: json.loads(value)
            for key, value in session.exec(
                select(Setting.key, Setting.value).where(
                    Setting.key.in_(("usage_export_url", "usage_export_token"))
                )
            ).all()
        }
        old_url = existing.get("usage_export_url")
        old_token = existing.get("usage_export_token")
        if "bearer_token" in payload.model_fields_set:
            bearer = payload.bearer_token.get_secret_value() if payload.bearer_token else ""
            token = None
            if bearer:
                token = old_token if sealed.unseal(old_token) == bearer else sealed.seal(bearer)
        else:
            token = old_token if old_url == payload.url else None
        values = {
            "usage_export_url": payload.url,
            "usage_export_token": token,
        }

        def guard(s):
            if not principal_mod.admin_now(s, principal):
                raise HTTPException(403, "admin role required")
            repo.record_config_save(s, ("usage_export_url", "usage_export_token"))

        repo.setting_set_many(session, values, guard=guard)
    exporter.configuration_changed()
    return {"url": payload.url}


@router.delete("/usage/export", status_code=204)
def delete_usage_export(principal: Principal = Depends(require_admin)):
    with Session(get_engine()) as session:
        fresh = principal_mod.refresh(session, principal)
        if fresh is None or not fresh.is_admin:
            raise HTTPException(403, "admin role required")

        def guard(s):
            if not principal_mod.admin_now(s, principal):
                raise HTTPException(403, "admin role required")
            repo.record_config_save(s, ("usage_export_url", "usage_export_token"))

        repo.setting_set_many(session, {
            "usage_export_url": None,
            "usage_export_token": None,
        }, guard=guard)
    exporter.disable()
    return Response(status_code=204)


@router.get("/usage", response_model=InstanceUsage)
async def get_instance_usage(
    response: Response,
    days: int = Query(default=7, ge=1, le=usage.MAX_DAYS),
    principal: Principal = Depends(current_principal),
):
    """Totals, a series to chart, and per-server / per-tool rollups.

    Pending counts are flushed first so a call made seconds ago is already
    visible — a dashboard that lags its own traffic by a flush interval reads as
    broken, and this is a rare, operator-driven read.

    Both the flush and the AGGREGATION run off the event loop. The rollups are
    several synchronous SQLite scans whose cost grows with servers x tools x
    hours, and this process serves `/s` proxy traffic and runs supervision on
    that same loop — one dashboard request must not stall them. The worker owns
    its own session: a session made on the loop is not the thread's to use.

    Authority is RE-READ in that worker, not taken from the entry-time principal:
    the flush is awaited first, and an admin can demote the caller or revoke the
    very token this request authenticated with while it waits. This body is the
    whole instance's server names and tool usage to an admin, so it fails closed
    on a principal that no longer resolves — the same rule every other decision
    made after an await follows (`principal.refresh`).

    `no-store` because the body is scoped to WHO asked: the totals are summed
    over the caller's visible servers alone, so a cached copy could be replayed
    to a different principal on a shared browser or by an intermediary."""

    def _compute() -> dict:
        with Session(get_engine()) as session:
            fresh = principal_mod.refresh(session, principal)
            if fresh is None:
                raise HTTPException(
                    status_code=401,
                    detail="control-plane auth required",
                    headers={"WWW-Authenticate": "Bearer"},
                )
            servers = policy.visible_servers(fresh, repo.list_servers(session))
            result = usage.instance_usage(session, servers, days=days)
            if days == 1:
                end = result["series"][-1]["bucket"] + timedelta(seconds=result["bucket_seconds"])
                result["unhealthy_onsets"] = hourly_unhealthy_onsets(session, fresh, result["since"], end)
            return result

    await usage.flush()
    payload = await asyncio.to_thread(_compute)
    response.headers["Cache-Control"] = "no-store"
    return InstanceUsage(**payload)


def _visible_server(session, principal, server_id):
    fresh = principal_mod.refresh(session, principal)
    if fresh is None:
        raise HTTPException(status_code=401, detail="control-plane auth required")
    return policy.require_visible_server(fresh, repo.get_server(session, server_id))


@router.get("/usage/outcomes")
def get_direct_outcomes(
    server_id: str, response: Response,
    days: int = Query(default=1, ge=1, le=usage.MAX_DAYS),
    principal: Principal = Depends(current_principal),
):
    with Session(get_engine()) as session:
        server = _visible_server(session, principal, server_id)
    store.flush()
    payload = store.report(server, days)
    with Session(get_engine()) as session:
        if _visible_server(session, principal, server_id).owner_id != server.owner_id:
            raise HTTPException(status_code=409, detail="Server owner changed")
    response.headers["Cache-Control"] = "no-store"
    return payload


@router.get("/usage/outcomes/recent")
def get_recent_outcomes(
    server_id: str, response: Response, principal: Principal = Depends(current_principal),
):
    with Session(get_engine()) as session:
        _visible_server(session, principal, server_id)
    store.flush()
    with Session(get_engine()) as session:
        server = _visible_server(session, principal, server_id)
        payload = recent.read(session, server)
    with Session(get_engine()) as session:
        if _visible_server(session, principal, server_id).owner_generation != server.owner_generation:
            raise HTTPException(status_code=409, detail="Server owner changed")
    response.headers["Cache-Control"] = "no-store"
    return payload
