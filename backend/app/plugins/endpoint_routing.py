"""Host-owned, default-deny routing for public hostnames reserved by controllers."""


import jwt
from app.auth import jwks
from app.auth.bearer import authenticate_data_token
from app.auth.control_plane import enforcement_enabled
from app.auth.middleware import host_allowed, host_only
from app.auth.principal import credential_principal, in_control_call
from app.config import get_settings
from app.db import get_engine, repo
from app.db.models import BUILTIN_RUNNER
from app.groups import registry
from app.plugins import controllers, endpoint_identity
from app.plugins.endpoint_identity import SCOPE
from app.runners.builtin import is_internal
from fastapi import HTTPException
from sqlmodel import Session
from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.responses import JSONResponse

_FORWARD = {
    b"host",
    b"origin",
    b"content-type",
    b"content-length",
    b"accept",
    b"last-event-id",
    b"mcp-session-id",
    b"mcp-protocol-version",
    b"mcp-method",
    b"mcp-name",
    b"mcp-request-id",
    b"mcp-related-query",
    b"accept-encoding",
}


def verify_assertion(headers, profile):
    values = headers.getlist(profile["header"])
    try:
        if len(values) != 1 or len(values[0]) > 16384:
            raise ValueError
        token = values[0]
        claims = jwt.decode(
            token,
            jwks.signing_key(profile["jwks"], token),
            algorithms=["RS256"],
            issuer=profile["issuer"],
            audience=profile["audience"],
            options={"require": ["iss", "aud", "exp", "iat"]},
        )
        if not all(
            claims.get(k) == v for k, v in profile.get("requiredClaims", {}).items()
        ):
            raise ValueError
        for key, permitted in profile["identities"].items():
            value = claims.get(key)
            if isinstance(value, str) and value in permitted:
                subject = claims.get(profile.get("userClaim"))
                return claims, controllers.signature(
                    [profile["issuer"], profile["audience"], key, value,
                     subject if isinstance(subject, str) else None]
                )
        raise ValueError
    except (jwt.PyJWTError, ValueError, TypeError, OverflowError):
        raise HTTPException(
            401, "A valid assertion for this endpoint is required"
        ) from None


async def enforce_target(request, server, session):
    """Rebind authorization to the exact row resolved by the actual dispatcher."""
    route = request.scope[SCOPE]
    if server.id.startswith("group:"):
        generation = repo.setting_get(session, "group.generations", {}).get(
            server.slug, "legacy"
        )
        target = f"{server.id}:{generation}"
    else:
        target = server.id
        generation = f"{server.created_at.isoformat()}/{server.owner_generation}"
    if (
        target != route["target"]
        or generation != route["generation"]
        or (not server.id.startswith("group:") and not server.mcp_http)
    ):
        raise HTTPException(403, "Target changed")
    privileged = server.runner == BUILTIN_RUNNER or (
        server.id.startswith("group:")
        and registry.includes_builtin(session, server.slug)
    )
    if privileged:
        if not enforcement_enabled(session):
            raise HTTPException(
                403, "Enable control-plane authentication for this target"
            )
        # The normal control-plane gate independently verifies its own recognized
        # identity and role before the request can enter a privileged bridge.
        from app.auth import oidc
        await oidc.warm_access_tokens(session, request)
        caller = credential_principal(request, session, provider_jwt=True)
        if caller is None or (server.id.startswith("group:") and not caller.is_admin):
            raise HTTPException(403, "Individual control-plane authorization required")
    elif route["auth"] == "bearer":
        authenticate_data_token(request, server)


class EndpointRouting:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        runtime = scope["app"].state.controllers
        # Clients cannot choose the principal binding carried to a bridge.
        internal_headers = {
            b"x-mcpe-session-binding",
            endpoint_identity.HEADER.encode(),
        }
        if any(k.lower() in internal_headers for k, _ in scope["headers"]) and not (
            scope["type"] == "http" and is_internal(Request(scope))
        ):
            scope = {
                **scope,
                "headers": [
                    (k, v)
                    for k, v in scope["headers"]
                    if k.lower() not in internal_headers
                ],
            }
        if not runtime.hosts:
            return await self.app(scope, receive, send)
        headers = Headers(scope=scope)
        hosts = headers.getlist("host")
        identities = [runtime.hosts.get(host_only(host).rstrip(".")) for host in hosts]
        if (
            scope["type"] == "http"
            and in_control_call()
            and is_internal(Request(scope))
        ):
            return await self.app(scope, receive, send)
        if not any(identities):
            return await self.app(scope, receive, send)
        if scope["type"] == "websocket":
            return await send({"type": "websocket.close", "code": 1008})
        try:
            if (
                len(hosts) != 1
                or len(headers.getlist("origin")) > 1
                or scope["method"] not in ("GET", "POST", "DELETE")
            ):
                raise HTTPException(403, "Invalid managed endpoint request")
            with Session(get_engine()) as session:
                identity = identities[0]
                row = controllers.read(session, identity)
                if not row:
                    raise HTTPException(404, "No active public endpoint")
                ok, _ = host_allowed(
                    hosts[0],
                    headers.get("origin"),
                    [row["hostname"]],
                    client_is_loopback=False,
                )
                if not ok:
                    raise HTTPException(403, "Untrusted origin")
                path = scope["path"]
                route = row.get("routes", {}).get(path)
                if (
                    not route
                    or get_settings().plugin_recovery
                    or row.get("boot") != controllers.BOOT
                    or scope.get("raw_path", path.encode()) != path.encode()
                ):
                    raise HTTPException(404, "No active public endpoint")
                if not controllers.lease_valid(session, identity, row):
                    raise HTTPException(503, "Endpoint awaiting verification")
                allowed = set(_FORWARD)
                binding = proof = None
                if route["auth"] == "assertion":
                    claims, binding = verify_assertion(headers, route["assertion"])
                    target = route["target"]
                    if target.startswith("group:"):
                        privileged = registry.includes_builtin(
                            session, target.split(":")[1]
                        )
                    else:
                        server = repo.get_server(session, target)
                        privileged = (
                            server is not None and server.runner == BUILTIN_RUNNER
                        )
                    if privileged:
                        proof = endpoint_identity.issue(identity, row, route, claims)
                else:
                    if len(headers.getlist("authorization")) != 1:
                        raise HTTPException(
                            401,
                            "Native bearer token required",
                            headers={"WWW-Authenticate": "Bearer"},
                        )
                    allowed.add(b"authorization")
            canonical = route["canonical"]
            inner = {
                **scope,
                SCOPE: route,
                "path": canonical,
                "raw_path": canonical.encode(),
                "headers": [
                    (k, v) for k, v in scope["headers"]
                    if k.lower() in allowed or (k.lower().startswith(b"mcp-param-") and
                        k.lower() != (route.get("assertion") or {}).get("header", "").encode())
                ],
            }
            if proof:
                inner["headers"].append(
                    (endpoint_identity.HEADER.encode(), proof.encode())
                )
            if binding:
                inner["headers"].append((b"x-mcpe-session-binding", binding.encode()))
        except HTTPException as exc:
            return await JSONResponse(
                {"detail": exc.detail}, exc.status_code, headers=exc.headers
            )(scope, receive, send)
        return await self.app(inner, receive, send)
