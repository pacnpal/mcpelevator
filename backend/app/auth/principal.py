"""WHO is calling the control plane — the one place identity is resolved.

Every /api handler that cares about identity depends on ``current_principal``;
nothing else inspects the Authorization header for identity. Resolution is
deterministic and upgrade-safe:

- enforcement OFF            -> the synthetic local admin (zero-config unchanged)
- ``MCPE_ADMIN_TOKEN`` match -> the synthetic env admin (break-glass, always admin)
- control token, user_id set -> that user's role/flags (a missing user row or a
                                Deactivated user fails closed: the credential is
                                treated as invalid)
- control token, no user_id  -> admin (tokens minted before multi-user, and
                                boot/recovery mints, keep full power on upgrade)
- Cloudflare Access identity -> the user named by its email, only on requests the
                                built-in bridge carried (``app.auth.cf_access``)
- Sign-in session            -> that session's user, only on /api (not /api/mcp),
                                with the CSRF header and no Authorization header
                                (``app.auth.sign_in``)
- provider access token      -> the user its Linked identity names, only where the
                                control MCP accepts credentials: its gate, the built-in
                                server's /s URL (a group bundling it: admins only), and
                                the /api calls it makes (``control_call``), never the
                                rest of /api (``app.auth.oidc.access_token_user``)

WHAT a principal may do lives in ``app.auth.policy`` — keep the two concerns
separate so authorization rules never re-derive identity.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Optional

from fastapi import Depends, HTTPException
from sqlmodel import Session
from starlette.requests import Request

from app.db import get_session, repo
from app.util import hash_token

ROLE_ADMIN = "admin"
ROLE_MEMBER = "member"

# Sentinel distinguishing "not yet resolved this request" from a cached None.
_UNRESOLVED = object()

# True while the control MCP runs one of its in-process /api calls. A client can't set
# it (it's no header), so a provider access token counts there and nowhere else on /api.
_CONTROL_CALL: ContextVar[bool] = ContextVar("mcpe_control_call", default=False)


@contextmanager
def control_call() -> Iterator[None]:
    """Resolve requests made inside this block as the control MCP's own /api calls."""
    reset = _CONTROL_CALL.set(True)
    try:
        yield
    finally:
        _CONTROL_CALL.reset(reset)


def in_control_call() -> bool:
    return _CONTROL_CALL.get()


def _effective_local_runners(user) -> bool:
    """EFFECTIVE permission, not the stored flag: policy permits every runner for
    admins regardless of the flag, and the SPA renders from this field — the two
    must agree, or an admin whose row happens to hold false gets a crippled form.
    The ONE calculation both resolution paths use (same discipline as
    ``is_env_admin_token``), so they can never disagree."""
    return bool(user.local_runners) or user.role == ROLE_ADMIN


@dataclass(frozen=True)
class Principal:
    """The resolved control-plane caller. ``user_id`` is None for the synthetic
    admins (enforcement off, the env break-glass token, or a legacy user-less
    control token) — they own nothing and see everything. ``token_id`` records
    WHICH stored credential authenticated the request (None when none did: the
    env token or the enforcement-off local operator), so re-authorization can
    fail closed if that credential is revoked while the request is queued."""

    user_id: Optional[str]
    name: str
    role: str
    local_runners: bool
    token_id: Optional[str] = None
    # The Sign-in session that authenticated the request, when one did.
    session_id: Optional[str] = None
    # The Linked identity (issuer, subject) a provider access token named, when one did.
    identity: Optional[tuple[str, str]] = None

    @property
    def is_admin(self) -> bool:
        return self.role == ROLE_ADMIN


# The synthetic admins are constants, not constructed per request, so identity
# comparisons and log lines stay deterministic.
LOCAL_ADMIN = Principal(user_id=None, name="local operator", role=ROLE_ADMIN, local_runners=True)
ENV_ADMIN = Principal(user_id=None, name="MCPE_ADMIN_TOKEN", role=ROLE_ADMIN, local_runners=True)
LEGACY_ADMIN = Principal(user_id=None, name="admin", role=ROLE_ADMIN, local_runners=True)


def _bearer(request: Request) -> str:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    return token.strip() if scheme.lower() == "bearer" else ""


def resolve(request: Request, session: Session) -> Optional[Principal]:
    """The request's principal, or None when it carries no usable control
    credential. Pure classification — never raises — so the auth-status endpoint
    and the gating dependency share one decision.

    Memoized on ``request.state`` (identity can't change mid-request — the header
    is fixed), so a gated handler that both passes the gate and asks for the
    principal costs one token/user lookup, not two."""
    cached = getattr(request.state, "mcpe_principal", _UNRESOLVED)
    if cached is not _UNRESOLVED:
        return cached
    principal = _resolve_uncached(request, session)
    request.state.mcpe_principal = principal
    return principal


def _resolve_uncached(request: Request, session: Session) -> Optional[Principal]:
    from app.auth.control_plane import enforcement_enabled  # circular-import guard

    # Enforcement OFF decides FIRST: the local operator is trusted in full
    # regardless of any bearer header — exactly the pre-multi-user behavior, where
    # /api never read the header at all. This must also outrank a stored MEMBER
    # login token: after an admin turns enforcement off, a browser still sending
    # its member credential must get the documented zero-config local-admin
    # surface, not a member view it can only escape by clearing the token.
    from app.plugins import endpoint_identity
    if request.headers.get(endpoint_identity.HEADER):
        return _endpoint_principal(request, session)
    if not enforcement_enabled(session):
        return LOCAL_ADMIN

    from app.auth import sign_in  # circular-import guard
    from app.runners.builtin import is_internal

    # A Cloudflare Access identity counts only on requests the built-in bridge
    # carried; see app.auth.cf_access for why it isn't trusted on all of /api.
    return credential_principal(
        request, session, cloudflare=is_internal(request), sign_in=sign_in.accepts(request),
        provider_jwt=in_control_call(),
    )


def credential_principal(
    request: Request, session: Session, *, cloudflare: bool = False, sign_in: bool = False,
    provider_jwt: bool = False,
) -> Optional[Principal]:
    """The principal the request's credential names, regardless of enforcement: the
    break-glass token, a control token, (when ``cloudflare``) a Cloudflare Access
    identity that matches a user, (when ``sign_in``) a live Sign-in session with its
    CSRF header, or (when ``provider_jwt``) a provider access token whose Linked
    identity names a user. None when it names nobody, or names a Deactivated user.
    Callers pass ``sign_in`` only from ``app.auth.sign_in.accepts``, so the cookie never
    counts on ``/s``, ``/g`` or ``/api/mcp``; ``provider_jwt`` only from the control
    MCP's gate and calls, the built-in server's (and its groups') check in the
    ``bearer`` provider, and the ``oauth`` provider's owner check (which always
    resolves for the built-in server and its groups)."""
    from app.auth import cf_access  # circular-import guard
    from app.auth import sign_in as sign_in_mod
    from app.auth.control_plane import is_env_admin_token

    token = _bearer(request)
    if is_env_admin_token(token):
        return ENV_ADMIN
    if token:
        row = repo.get_token_by_hash(session, hash_token(token))
        if row is not None and row.scope == "control":
            if row.user_id is None:
                # Legacy/boot mint: admin, but bound to THIS token row so a
                # revocation mid-request fails re-authorization (see refresh).
                return Principal(
                    user_id=None, name=LEGACY_ADMIN.name, role=ROLE_ADMIN,
                    local_runners=True, token_id=row.id,
                )
            user = repo.get_user(session, row.user_id)
            if user is not None and user.active:
                return Principal(
                    user_id=user.id, name=user.name, role=user.role,
                    local_runners=_effective_local_runners(user),
                    token_id=row.id,
                )
            # else: dangling credential or a Deactivated user — fail closed.
    from app.plugins import endpoint_identity
    if request.headers.get(endpoint_identity.HEADER):
        return _endpoint_principal(request, session)
    if cloudflare:
        user = cf_access.user(session, request)
        if user is not None:
            return Principal(
                user_id=user.id, name=user.name, role=user.role,
                local_runners=_effective_local_runners(user),
            )
    if sign_in and not request.headers.get("authorization"):
        row = sign_in_mod.current(request, session)
        user = repo.get_user(session, row.user_id) if row is not None else None
        if user is not None and user.active:
            return Principal(
                user_id=user.id, name=user.name, role=user.role,
                local_runners=_effective_local_runners(user), session_id=row.id,
            )
    if provider_jwt and token:
        caller = provider_jwt_principal(session, token)
        if isinstance(caller, Principal):
            return caller  # UNKNOWN grants nothing here
    return None


def _endpoint_principal(request, session):
    from app.plugins import endpoint_identity

    user = endpoint_identity.user(request, session)
    if user is None:
        return None
    return Principal(user_id=user.id, name=user.name, role=user.role,
                     local_runners=_effective_local_runners(user))


def provider_jwt_principal(session: Session, token: str):
    """The principal a provider access token names through its Linked identity: a
    Principal, None when it names no one, or ``oidc.UNKNOWN`` when that couldn't be told
    (callers that narrow access on the answer refuse then)."""
    from app.auth import oidc  # circular-import guard

    user = oidc.resolve_access_token(session, token)
    if user is None or user is oidc.UNKNOWN:
        return user
    return Principal(
        user_id=user.id, name=user.name, role=user.role,
        local_runners=_effective_local_runners(user),
        identity=(user.oidc_issuer, user.oidc_subject),
    )


def refresh(session: Session, principal: Principal) -> Optional[Principal]:
    """Re-read a principal's authority from the DB — the check-time truth for
    authorization decisions made INSIDE a serialized write. A request resolves its
    principal once at entry; while it is queued an admin may demote the user,
    revoke their local-runner permission, or REVOKE THE VERY TOKEN the request
    authenticated with (all committed under the config write lock) — so both the
    credential and the user are re-validated here, not just the role. Returns None
    when either is gone — the caller should fail closed (401). Credential-less
    synthetic principals (env token, enforcement-off local operator) are immutable
    and returned unchanged."""
    from app.auth.control_plane import enforcement_enabled  # circular-import guard
    from app.auth import sign_in
    from app.db.models import SignInSession, Token  # local import: models must not import auth

    if principal is LOCAL_ADMIN:
        # The enforcement-off synthetic is only valid WHILE enforcement stays off:
        # an anonymous request resolved before a concurrent enforcement enable must
        # not carry local-admin power into a serialized write that commits after
        # it (e.g. minting a durable control token past the flip). The env admin
        # below is different — that credential can't be revoked at runtime.
        return principal if not enforcement_enabled(session) else None

    if principal.token_id is not None and session.get(Token, principal.token_id) is None:
        return None  # the presented credential was revoked while we were queued
    if principal.session_id is not None and not sign_in.live(
        session.get(SignInSession, principal.session_id)
    ):
        return None  # the Sign-in session ended or expired while we were queued
    if principal.user_id is None:
        return principal
    user = repo.get_user(session, principal.user_id)
    if user is None or not user.active:
        return None  # deleted or deactivated while we were queued
    if principal.identity is not None and (user.oidc_issuer, user.oidc_subject) != principal.identity:
        return None  # the Linked identity the access token named was unlinked
    return Principal(
        user_id=user.id, name=user.name, role=user.role,
        local_runners=_effective_local_runners(user),
        token_id=principal.token_id, session_id=principal.session_id,
        identity=principal.identity,
    )


def admin_now(session: Session, principal: Principal) -> bool:
    """Is the CALLER still an admin, judged on committed state? For re-authorizing
    INSIDE a serialized write (or after any await): the router-level
    ``require_admin`` runs at request entry, and a demotion or deletion of the
    caller can commit while the request waits. ``expire_all`` first so the request
    session's identity map can't satisfy the re-read with the entry-time row."""
    session.expire_all()
    fresh = refresh(session, principal)
    return fresh is not None and fresh.is_admin


def current_principal(request: Request, session: Session = Depends(get_session)) -> Principal:
    """FastAPI dependency: the caller's principal. Raises the same 401 shape as
    ``require_control_plane`` when none resolves — handlers behind the gate should
    never see that in practice, but failing closed here means a handler can rely
    on always holding a Principal."""
    principal = resolve(request, session)
    if principal is None:
        raise HTTPException(
            status_code=401,
            detail="control-plane auth required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return principal


def require_admin(request: Request, session: Session = Depends(get_session)) -> Principal:
    """FastAPI dependency for admin-only routers/handlers (settings writes, groups,
    user management). 403 (not 404): these routes aren't per-resource, so there is
    no existence to hide — a member should learn they lack the role."""
    principal = current_principal(request, session)
    if not principal.is_admin:
        raise HTTPException(status_code=403, detail="admin role required")
    return principal
