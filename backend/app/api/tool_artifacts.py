"""Project Playground resource links into scoped reads of the originating MCP Server."""

import json
from time import monotonic

from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException
from pydantic import AnyUrl, ValidationError

from app.auth.principal import Principal
from app.db.models import Server

_ARTIFACT_META = "mcpelevator.io/artifact"
_KINDS = {"source", "preview", "export"}
_HANDLE_TTL_SECONDS = 300
MAX_RESOURCE_URI_LENGTH = 8192
MAX_HANDLE_LENGTH = 64 * 1024

# Lifecycle of the Playground result. A gateway restart makes existing links unavailable.
_cipher = Fernet(Fernet.generate_key())


def _uri(value: object) -> str | None:
    if not isinstance(value, str) or not 0 < len(value) <= MAX_RESOURCE_URI_LENGTH:
        return None
    try:
        AnyUrl(value)
    except ValidationError:
        return None
    # MCP resource URIs are protocol identifiers. Keep the publisher's spelling.
    return value


def _scope(server: Server, principal: Principal) -> list:
    actor = principal.user_id or [principal.name, principal.token_id]
    return [actor, server.id, server.owner_id, server.config_hash]


def _issue(uri: str, server: Server, principal: Principal) -> str:
    payload = json.dumps([_scope(server, principal), uri, monotonic() + _HANDLE_TTL_SECONDS], ensure_ascii=False)
    return _cipher.encrypt(payload.encode()).decode()


def resolve_artifact_handle(handle: str, server: Server, principal: Principal) -> str:
    """Resolve only a handle issued for this caller and the current Server definition."""
    try:
        encoded = handle.encode()
        if len(encoded) > MAX_HANDLE_LENGTH:
            raise InvalidToken
        scope, uri, deadline = json.loads(_cipher.decrypt(encoded))
    except InvalidToken as exc:
        raise HTTPException(404, "resource unavailable") from exc
    if scope != _scope(server, principal):
        raise HTTPException(404, "resource unavailable")
    if monotonic() >= deadline:
        raise HTTPException(410, "resource link expired")
    return uri


def project_tool_content(
    blocks, server: Server, principal: Principal, origin_config_hash: str | None
) -> list[dict]:
    matches_origin = server.config_hash == origin_config_hash
    content = []
    for item in blocks:
        block = item.model_dump(mode="json")
        if block.get("type") == "resource_link":
            # Only the gateway may supply a dashboard handle.
            block.pop("artifact", None)
            if matches_origin and (artifact := _project_link(block, server, principal)):
                block["artifact"] = artifact
        content.append(block)
    return content


def _project_link(block: dict, server: Server, principal: Principal) -> dict:
    meta = block.get("meta")
    declared = meta.get(_ARTIFACT_META) if isinstance(meta, dict) else None
    if not isinstance(declared, dict):
        declared = {}

    current = _uri(declared.get("currentUri"))
    current_target = AnyUrl(current) if current else None
    exact = _uri(declared.get("versionedUri"))
    revision = declared.get("revision")
    kind = declared.get("kind")
    artifact = {}
    if isinstance(kind, str) and kind in _KINDS:
        artifact["kind"] = kind
    if exact and AnyUrl(exact) != current_target:
        artifact["uri"] = exact
        artifact["handle"] = _issue(exact, server, principal)
        if isinstance(revision, str) and len(revision) <= 128 and revision.strip():
            artifact["revision"] = revision.strip()
    elif (
        "versionedUri" not in declared
        and (uri := _uri(block.get("uri")))
        and AnyUrl(uri) != current_target
    ):
        artifact["handle"] = _issue(uri, server, principal)
    if current:
        artifact["current_handle"] = _issue(current, server, principal)
    return artifact
