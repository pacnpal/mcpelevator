"""Short-lived, origin-issued evidence carried across the built-in bridge only."""

import secrets
import time

import jwt
from app.auth.control_plane import enforcement_enabled
from app.db import repo
from app.plugins import controllers
from app.runners.builtin import is_internal
from fastapi import HTTPException
from sqlmodel import Session
from starlette.requests import Request

HEADER = "x-mcpe-endpoint-assertion"
SCOPE = "mcpe.managed_endpoint"
_KEY = secrets.token_bytes(32)


def issue(identity, row, route, claims):
    profile = route["assertion"]
    claim = profile.get("userClaim")
    name = claims.get(claim)
    if not isinstance(name, str) or name not in profile["identities"].get(claim, ()):
        return None
    return jwt.encode(
        {
            "sub": name,
            "package": identity,
            "revision": row["revision"],
            "path": route["path"],
            "aud": "internal-control-mcp",
            "profile": controllers.signature(route),
            "exp": min(int(claims["exp"]), int(time.time()) + 90),
        },
        _KEY,
        algorithm="HS256",
    )


def user(request: Request, session: Session):
    proof = request.headers.get(HEADER)
    if not proof or not (SCOPE in request.scope or is_internal(request)):
        return None
    if not enforcement_enabled(session):
        return None
    try:
        data = jwt.decode(
            proof,
            _KEY,
            algorithms=["HS256"],
            audience="internal-control-mcp",
            options={"require": ["exp", "sub"]},
        )
        row = controllers.read(session, data["package"])
        route = row["routes"].get(data["path"])
        if (
            not route
            or row["revision"] != data["revision"]
            or controllers.signature(route) != data["profile"]
        ):
            return None
        if not controllers.lease_valid(session, data["package"], row):
            return None
        target = controllers.registry_view(session).get(route["target"])
        if (
            not target
            or target["generation"] != route["generation"]
            or target["path"] != route["canonical"]
        ):
            return None
        match = repo.match_user_by_name(session, data["sub"])
        if (
            match
            and match.control_mcp
            and (not route["target"].startswith("group:") or match.role == "admin")
        ):
            return match
    except (jwt.PyJWTError, KeyError, ValueError, HTTPException):
        pass
    return None
