"""Authorization for a Server with a managed personal account."""

from app import sealed
from app.auth.bearer import _bearer_token
from app.db import get_engine, repo
from app.util import hash_token
from fastapi import HTTPException
from sqlmodel import Session

from .lifecycle import check_transfer
from .runtime import profile_for, profile_key

OWNER_HEADER = "x-mcpe-owner-token"
OWNER_SCOPE = "mcpe.owner_token_hash"


def require_owner(session, server, token_hash):
    check_transfer(server.id)
    if not token_hash:
        raise HTTPException(
            401,
            "An owner-bound Server token is required.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    key = profile_key(server)
    value = (server.env or {}).get(key)
    if sealed.is_sealed(value):
        value = sealed.unseal(value)
    if value != profile_for(server):
        raise HTTPException(403, "Rebuild account setup for the current owner.")
    credential = repo.get_token_by_hash(session, token_hash)
    if (
        credential
        and server.owner_id is not None
        and credential.user_id == server.owner_id
        and credential.scope == server.id
    ):
        owner = repo.get_user(session, server.owner_id)
        if owner and owner.active:
            return
    raise HTTPException(403, "This credential does not authorize the personal account.")


def authorize_direct(request, server):
    if profile_key(server):
        token = request.headers.get(OWNER_HEADER) or _bearer_token(request)
        with Session(get_engine()) as session:
            require_owner(session, server, hash_token(token) if token else None)


def authorize_member(request, server_id, generation):
    with Session(get_engine()) as session:
        server = repo.get_server(session, server_id)
        if server is None or server.owner_generation != generation:
            raise HTTPException(403, "The personal account has changed.")
        require_owner(session, server, request.scope.get(OWNER_SCOPE))
