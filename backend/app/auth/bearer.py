"""The ``bearer`` auth provider — validates ``Authorization: Bearer <token>``
against the hashed tokens in the database."""

from __future__ import annotations

from fastapi import HTTPException
from sqlmodel import Session
from starlette.requests import Request

from app.db import get_engine, repo
from app.db.models import BUILTIN_RUNNER, Server
from app.util import hash_token


VERIFIED_DATA_BEARER = "mcpe.verified_data_bearer"


def _bearer_token(request: Request) -> str:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    return token.strip() if scheme.lower() == "bearer" else ""


class BearerProvider:
    name = "bearer"

    async def authenticate(self, request: Request, server: Server) -> None:
        from app.auth import cf_access  # circular-import guard
        from app.auth.principal import credential_principal
        from app.groups import registry

        group = server.id.removeprefix("group:") if server.id.startswith("group:") else None
        with Session(get_engine()) as session:
            # The built-in mcpelevator server IS the control plane, which authorizes
            # each call as its caller, so it also opens to the credentials the control
            # plane accepts: the break-glass token, any control token, a Cloudflare
            # Access identity matching a user, or a provider access token naming a
            # linked user. A group bundling it opens to an ADMIN's such credential only:
            # groups are an admin-owned surface, and a member's login must not reach the
            # other members' tools.
            if server.runner == BUILTIN_RUNNER or (
                group is not None and registry.includes_builtin(session, group)
            ):
                caller = credential_principal(request, session, cloudflare=True, provider_jwt=True)
                if caller is not None and (group is None or caller.is_admin):
                    return
                # A Cloudflare sign-in that didn't open the server (no single user, an
                # assertion that didn't verify, a member at a group) is answered with
                # its reason. Falling through would 401 the edge's own token, and a
                # 401 sends an OAuth client back through a sign-in that can't fix it.
                if request.headers.get(cf_access.HEADER) and not _bearer_token(request).startswith("mcpe_"):
                    if caller is not None:
                        raise HTTPException(
                            status_code=403,
                            detail=f"Cloudflare Access signed you in as {caller.name}, but only "
                            "an admin opens a group that includes the built-in server",
                        )
                    from app.control_mcp import _refusal

                    raise _refusal(request, True)
        authenticate_data_token(request, server)


def authenticate_data_token(request: Request, server: Server) -> None:
    """Validate only a native data-plane token and its target scope."""
    with Session(get_engine()) as session:
        token = _bearer_token(request)
        if not token:
            raise HTTPException(
                status_code=401,
                detail="missing bearer token",
                headers={"WWW-Authenticate": "Bearer"},
            )
        record = repo.get_token_by_hash(session, hash_token(token))
        if record is None:
            raise HTTPException(
                status_code=401,
                detail="invalid token",
                headers={"WWW-Authenticate": 'Bearer error="invalid_token"'},
            )
        scope, credential_id = record.scope, record.id
    # "all" (the default) authorizes every bearer-protected surface. Otherwise the
    # scope must equal this surface's id: a real server id for a /s/<slug> request,
    # or the synthetic "group:<name>" id for a /g/<name> request (see
    # app.groups.hub.group_server). So a group-A token reaching group B — or any
    # server — is rejected exactly like a wrong-server token, and a per-server token
    # can't authorize a group bundle.
    if scope != "all" and scope != server.id:
        raise HTTPException(
            status_code=403,
            detail="token not authorized for this server",
            headers={"WWW-Authenticate": 'Bearer error="insufficient_scope"'},
        )

    request.scope[VERIFIED_DATA_BEARER] = credential_id
