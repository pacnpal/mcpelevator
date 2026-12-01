"""Admin binding of reviewed tool policies to a Server revision."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field
from sqlmodel import Session

from app.auth.principal import Principal, admin_now, require_admin
from app.db import get_session, repo
from app.lifecycle.store import record_change
from app.plugins.blueprints import WireModel, packages
from app.plugins.tool_policy import PolicyPackage
from app.registry import service

router = APIRouter(prefix="/servers/{server_id}/tool-policies")
Database = Annotated[Session, Depends(get_session)]
Admin = Annotated[Principal, Depends(require_admin)]


class Selection(WireModel):
    policies: list[Annotated[str, Field(max_length=161)]] = Field(max_length=32)


def _server(session, server_id):
    server = repo.get_server(session, server_id)
    if server is None:
        raise HTTPException(404, "Server not found")
    return server


def _pins(bindings):
    return [{key: row[key] for key in ("policy", "package", "digest")} for row in bindings]


@router.get("")
def bindings(server_id: str, session: Database, principal: Admin):
    return _pins(_server(session, server_id).tool_policies or [])


@router.put("")
def bind(server_id: str, body: Selection, session: Database, principal: Admin):
    with service.config_write_lock():
        session.expire_all()
        server = _server(session, server_id)
        available = {}
        for item in packages(PolicyPackage, session=session):
            if item.review(session)["enabled"]:
                for contribution in item.package.contributes:
                    key = f"{item.package.id}/{contribution.id}"
                    if key in available:
                        raise HTTPException(409, "Ambiguous policy")
                    available[key] = {
                        "policy": key, "package": item.id, "digest": item.digest,
                        "deny": sorted(set(contribution.deny)),
                    }
        selected = []
        for key in sorted(set(body.policies)):
            if key not in available:
                raise HTTPException(409, "Required policy is unavailable")
            selected.append(available[key])
        if selected == (server.tool_policies or []):
            if not admin_now(session, principal):
                raise HTTPException(403, "Admin role required")
            return _pins(selected)

        server.tool_policies = selected
        server.config_hash = service.compute_hash(server)
        session.flush()
        if not admin_now(session, principal):
            raise HTTPException(403, "Admin role required")
        record_change(session, "config_saved", server)
        repo.save_server(session, server)
        return _pins(selected)
