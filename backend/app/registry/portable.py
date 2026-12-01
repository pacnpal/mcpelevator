"""mcpelevator's own server export format: move server configs between instances.

One JSON document, ``{"format": "mcpelevator.servers", "version": 1, "servers": [...]}``,
holds each server's whole launch + exposure config (every field ``service.prepare_server``
takes) and its plain env values. Sealed env values, declared bindings and known
HTTP credential headers are listed by key under ``withheld_env``, and the upstream OAuth client
secret is reduced to ``withheld_oauth_client_secret: true``. Nothing instance-bound is
exported either (id, slug, owner, OAuth tokens, reviewed tool policies), so a document
imported elsewhere creates fresh, disabled servers owned by the importer.

``service.import_mcp_servers`` is the standard ``{"mcpServers": {...}}`` paste; this
module is the lossless round-trip. ``POST /api/servers/import`` takes either, telling them
apart by ``format``.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, ValidationError
from sqlmodel import Session

from app import sealed
from app.account_setup.runtime import profile_key
from app.api.schemas import AuthProvider, OauthClientMode, ToolOverride
from app.auth.policy import LOCAL_RUNNERS
from app.db.models import BUILTIN_RUNNER, RUNNERS, Server
from app.registry import service

FORMAT = "mcpelevator.servers"
VERSION = 1

# Legacy HTTP imports stored credential headers as plain env. These names have
# credential semantics on HTTP runners, independently of their storage format.
_CREDENTIAL_HEADERS = {
    "authorization", "proxy-authorization", "cookie", "set-cookie", "api-key", "x-api-key",
    "cf-access-jwt-assertion", "cf-access-client-secret",
}


class PortableServer(BaseModel):
    """One exported server. Field names match ``service.prepare_server`` so an import is
    a straight hand-off; ``test_portable_covers_every_launch_field`` keeps them in step."""

    model_config = ConfigDict(extra="forbid")

    name: StrictStr = Field(min_length=1)
    runner: StrictStr
    command: StrictStr = ""
    args: list[StrictStr] = []
    run_args: list[StrictStr] = []
    # Plain (non-secret) values only.
    env: dict[StrictStr, StrictStr] = {}
    # Keys whose secret values were left out of the export: set them before enabling.
    withheld_env: list[StrictStr] = []
    cwd: Optional[StrictStr] = None
    setup_script: StrictStr = ""
    repo_url: StrictStr = ""
    repo_ref: StrictStr = ""
    post_clone_script: StrictStr = ""
    openapi_document: StrictStr = ""
    graphql_schema: StrictStr = ""
    pin_mcp1: StrictBool = False
    mcp_http: StrictBool = True
    rest_openapi: StrictBool = False
    disabled_tools: list[StrictStr] = []
    tool_overrides: dict[StrictStr, ToolOverride] = {}
    normalize_schema_dialect: StrictBool = False
    serialize_client_requests: StrictBool = False
    attach_stderr_on_error: StrictBool = False
    auth_provider: AuthProvider = "inherit"
    oauth: StrictBool = False
    oauth_scopes: StrictStr = ""
    oauth_client_id: Optional[StrictStr] = None
    withheld_oauth_client_secret: StrictBool = False
    oauth_client_mode: OauthClientMode = "inherit"
    idle_timeout_s: Optional[StrictInt] = None
    start_timeout_s: Optional[StrictInt] = None
    repo_build_timeout_s: Optional[StrictInt] = None
    health_check_tool: Optional[StrictStr] = None
    health_check_arguments: Optional[dict[str, Any]] = None
    health_check_command: Optional[StrictStr] = None
    health_check_interval_s: Optional[StrictInt] = None
    # A detached server's declared bindings (None for an ordinary server).
    required_env: Optional[list[StrictStr]] = None


# Keys of PortableServer that aren't prepare_server parameters (handled here instead).
_EXPORT_ONLY = {"withheld_env", "withheld_oauth_client_secret"}


class Omitted(BaseModel):
    name: str
    reason: str


class ServerExport(BaseModel):
    format: Literal["mcpelevator.servers"] = FORMAT
    version: Literal[1] = VERSION
    exported_at: str
    servers: list[PortableServer]
    # Servers the export could not carry (informational; an import ignores it). The
    # built-in control server is left out silently: every instance has its own.
    omitted: list[Omitted] = []


def is_portable(data: dict) -> bool:
    label = data.get("format")
    if isinstance(label, str) and label != FORMAT:
        raise ValueError("unsupported server export format")
    return label == FORMAT


def _omit_reason(server: Server) -> str | None:
    if server.runner not in RUNNERS:
        return f"{server.runner} servers are bound to this instance"
    if profile_key(server):
        return "its personal account is bound to this instance"
    if server.tool_policies:
        return "it carries tool policies reviewed on this instance"
    return None


def portable_server(server: Server) -> PortableServer:
    env = dict(server.env or {})
    withheld = set(sealed.secret_keys(env)) | (set(server.required_env or []) & env.keys())
    if server.runner in ("remote", "openapi", "graphql"):
        withheld.update(key for key in env if key.lower() in _CREDENTIAL_HEADERS)
    fields = {
        key: getattr(server, key)
        for key in PortableServer.model_fields
        if key not in _EXPORT_ONLY
        and key not in {"env", "args", "run_args", "disabled_tools", "tool_overrides"}
    }
    return PortableServer.model_validate({
        **fields,
        "args": list(server.args or []),
        "run_args": list(server.run_args or []),
        "env": {k: v for k, v in env.items() if k not in withheld},
        "withheld_env": sorted(withheld),
        # Nullable JSON columns: a row from before the column existed holds NULL.
        "disabled_tools": list(server.disabled_tools or []),
        "tool_overrides": {k: dict(v) for k, v in (server.tool_overrides or {}).items()},
        "setup_script": server.setup_script or "",
        "repo_url": server.repo_url or "",
        "repo_ref": server.repo_ref or "",
        "post_clone_script": server.post_clone_script or "",
        "openapi_document": server.openapi_document or "",
        "graphql_schema": server.graphql_schema or "",
        "oauth_scopes": server.oauth_scopes or "",
        "oauth_client_mode": server.oauth_client_mode or "inherit",
        "pin_mcp1": bool(server.pin_mcp1),
        "normalize_schema_dialect": bool(server.normalize_schema_dialect),
        "serialize_client_requests": bool(server.serialize_client_requests),
        "attach_stderr_on_error": bool(server.attach_stderr_on_error),
        "oauth": bool(server.oauth),
        "withheld_oauth_client_secret": bool(server.oauth_client_secret),
        "health_check_arguments": dict(server.health_check_arguments or {}) or None,
        "required_env": (
            sorted(server.required_env) if server.required_env is not None else None
        ),
    })


def export_servers(servers: list[Server]) -> ServerExport:
    exported: list[PortableServer] = []
    omitted: list[Omitted] = []
    for server in servers:
        if server.runner == BUILTIN_RUNNER:
            continue  # every instance provisions its own
        reason = _omit_reason(server)
        if reason:
            omitted.append(Omitted(name=server.name, reason=reason))
        else:
            exported.append(portable_server(server))
    return ServerExport(
        exported_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        servers=exported,
        omitted=omitted,
    )


def _entry_name(entry: object, index: int) -> str:
    if isinstance(entry, dict) and isinstance(entry.get("name"), str) and entry["name"].strip():
        return entry["name"]
    return f"servers[{index}]"


def _validation_reason(exc: ValidationError) -> str:
    first = exc.errors()[0]
    where = ".".join(str(p) for p in first.get("loc", ())) or "entry"
    return f"{where}: {first.get('msg', 'invalid')}"


def import_servers(
    session: Session,
    data: dict,
    *,
    owner_id: Optional[str] = None,
    allow_local: bool = True,
) -> tuple[list[Server], list[dict], list[dict]]:
    """Create one disabled server per entry of an exported document.

    Same contract as ``service.import_mcp_servers``: ``(created, skipped, warnings)``, a
    bad entry is skipped with its reason and never fails the rest, and local-runner
    entries a restricted member may not create are skipped per entry. ``warnings`` names
    the secrets each created server still needs before it can be enabled.
    """
    version = data.get("version")
    if type(version) is not int or version != VERSION:
        raise ValueError(
            f"unsupported {FORMAT} version {data.get('version')!r}; this instance reads version {VERSION}"
        )
    entries = data.get("servers")
    if not isinstance(entries, list):
        raise ValueError(f"a {FORMAT} document needs a 'servers' list")

    created: list[Server] = []
    skipped: list[dict] = []
    warnings: list[dict] = []
    for index, raw in enumerate(entries):
        name = _entry_name(raw, index)
        try:
            entry = PortableServer.model_validate(raw)
        except ValidationError as exc:
            skipped.append({"name": name, "reason": _validation_reason(exc)})
            continue
        conflicts = entry.env.keys() & (set(entry.withheld_env) | set(entry.required_env or []))
        if conflicts:
            reason = "Plain env contains declared bindings: " + ", ".join(sorted(conflicts))
            skipped.append({"name": name, "reason": reason})
            continue
        if entry.runner not in RUNNERS:
            skipped.append({"name": name, "reason": f"unknown runner {entry.runner!r}"})
            continue
        if not allow_local and service.effective_runner(entry.runner, entry.command) in LOCAL_RUNNERS:
            skipped.append({"name": name, "reason": "your account may not create local-runner servers"})
            continue
        fields = entry.model_dump(exclude=_EXPORT_ONLY)
        notes: list[str] = []
        try:
            server = service.create_server(
                session,
                **fields,
                enabled=False,
                source="import",
                owner_id=owner_id,
                warnings_sink=notes,
            )
        except (ValueError, TypeError) as exc:
            skipped.append({"name": name, "reason": str(exc)})
            continue
        created.append(server)
        if entry.withheld_env:
            notes.append(
                "secret values were not exported; set "
                + ", ".join(entry.withheld_env)
                + " before enabling"
            )
        if entry.withheld_oauth_client_secret:
            notes.append("the upstream OAuth client secret was not exported; enter it again")
        if notes:
            warnings.append({"name": server.name, "warnings": notes})
    return created, skipped, warnings
