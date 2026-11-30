"""Author and run synthetic verification cases against a Server's MCP tools."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Annotated, Literal
from uuid import UUID, uuid4

import httpx2
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastmcp import Client
from fastmcp.client.transports import http as mcp_http
from jsonschema import Draft202012Validator, SchemaError
from jsonschema.validators import validator_for
from mcp import MCPError, types
from referencing import Registry
from referencing.exceptions import Unresolvable
from pydantic import (
    BaseModel, ConfigDict, Field, JsonValue, StringConstraints, ValidationError, model_validator,
)
from sqlmodel import Session, select

from app.auth import cf_access, policy
from app.auth.middleware import enforce, resolve
from app.auth.oauth_store import ServerTokenStorage
from app.auth.sign_in import BROWSER_HEADERS
from app.auth.principal import Principal, current_principal, refresh
from app.bridge.discovery import complete_tools, incomplete_listing
from app.bridge.host import UPSTREAM_META_KEY
from app.config import get_settings
from app.db import get_engine, repo
from app.db.models import BUILTIN_RUNNER, Server
from app.db.playground_case import SavedPlaygroundCase
from app.groups import registry as group_registry
from app.outcomes.calls import observe
from app.outcomes.member import VERIFICATION_GUARD, VerificationDispatch
from app.plugins import rehearsal
from app.plugins.publication_cases import RehearsalEvidence
from app.registry.settings import default_auth_provider
from app.registry.service import config_write_lock
from app.runners.builtin import ORIGINAL_HOST_HEADER
from app.util import slugify
from app.verification import contracts

router = APIRouter(prefix="/servers/{server_id}/playground/cases")
Caller = Annotated[Principal, Depends(current_principal)]
VerificationToken = Annotated[str | None, Header(alias="X-MCPE-Verification-Token")]


class Assertion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pointer: str = Field(max_length=512, pattern=r"^(?:/(?:[^~]|~[01])*)?$")
    equals: JsonValue


class CaseInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    tool_name: str = Field(min_length=1, max_length=1024)
    arguments: dict[str, JsonValue]
    assertions: list[Assertion] = Field(min_length=1, max_length=32)
    required_for_publication: bool = False
    publication_group: str | None = Field(default=None, max_length=128, pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$")
    timeout_s: float = Field(default=60, ge=1, le=300)

    @model_validator(mode="after")
    def finite_json(self):
        try:
            json.dumps(self.arguments, allow_nan=False)
            json.dumps([assertion.equals for assertion in self.assertions], allow_nan=False)
        except ValueError as exc:
            raise ValueError("case values must be valid JSON") from exc
        return self


class CaseView(CaseInput):
    id: UUID
    route: str
    upstream_name: str
    contract_revision: str
    pending_run_id: UUID | None
    reconcile_after: float | None


class RunTarget(BaseModel):
    route: str
    server_id: str
    server_slug: str
    tool_name: str
    upstream_name: str


class RunResult(BaseModel):
    status: Literal["passed", "failed", "unknown"]
    failure: Literal["target", "schema", "assertion", "tool", "protocol", "transport", "deadline"] | None = None
    detail: str | None = None
    pointer: str | None = None
    target: RunTarget | None = None


def _failure(category, *, unknown: bool = False, **details) -> RunResult:
    return RunResult(status="unknown" if unknown else "failed", failure=category, **details)


def _visible(session: Session, server_id: str, caller: Principal) -> Server:
    fresh = refresh(session, caller)
    if fresh is None:
        raise HTTPException(
            status_code=401, detail="control-plane auth required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return policy.require_visible_server(fresh, repo.get_server(session, server_id))


def _case(session: Session, server: Server, case_id: UUID) -> SavedPlaygroundCase:
    row = session.get(SavedPlaygroundCase, (server.id, str(case_id)))
    if row is None or row.owner_id != server.owner_id:
        raise HTTPException(status_code=404, detail="saved case not found")
    return row


def _view(row: SavedPlaygroundCase) -> CaseView:
    return CaseView(
        **row.definition, id=row.id, route=row.route, upstream_name=row.upstream_name,
        contract_revision=row.contract_revision,
        pending_run_id=row.pending_run_id, reconcile_after=row.reconcile_after,
    )


def _route(server: Server) -> str:
    return f"/s/{server.slug}/mcp"


def _target_snapshot(server: Server) -> tuple:
    return (
        server.owner_id, server.owner_generation, server.config_hash,
        server.slug, server.enabled, server.auth_provider,
    )


def _verification_headers(request: Request, token: str | None) -> list[tuple[bytes, bytes]]:
    headers = [(key, value) for key, value in request.scope["headers"]
               if key.decode() not in BROWSER_HEADERS | {"x-mcpe-verification-token"}
               and not (token is not None and key == b"authorization")]
    if token is not None:
        if len(token) > 8192 or not token.isascii() or any(ord(char) < 33 for char in token):
            raise HTTPException(status_code=403, detail="invalid verification route credential")
        headers.append((b"authorization", f"Bearer {token}".encode("ascii")))
    return headers


async def _direct_headers(request: Request, server: Server, token: str | None) -> dict[str, str]:
    if not server.mcp_http:
        raise HTTPException(status_code=409, detail="direct MCP exposure is disabled")
    # Judge the real endpoint's policy using this peer and Host/Origin. Never
    # let an /api sign-in cookie or CSRF header reach the data plane.
    headers = _verification_headers(request, token)
    path = _route(server)
    target = Request({**request.scope, "path": path, "raw_path": path.encode(),
                      "query_string": b"", "headers": headers, "state": {}})
    try:
        await enforce(target, server)
        if server.runner == BUILTIN_RUNNER:
            from app.control_mcp import authorize_edge

            authorize_edge(target)
    except HTTPException as exc:
        # This is the target credential, which is independent of the dashboard login.
        raise HTTPException(
            status_code=403, detail=f"Direct route access refused: {exc.detail}",
        ) from exc
    if server.runner != BUILTIN_RUNNER:
        return {}
    return {
        **{key: target.headers[key] for key in ("authorization", cf_access.HEADER)
           if key in target.headers},
        ORIGINAL_HOST_HEADER: target.headers.get("host", ""),
    }


def _running_unit(request: Request, server: Server):
    unit = request.app.state.supervisor.unit(server.id)
    if (
        not server.enabled or unit is None or unit.state != "running" or unit.port is None
        or unit.slug != server.slug or unit.config_hash != server.config_hash
    ):
        raise HTTPException(status_code=409, detail="current Server activation is not running")
    return unit, unit.pid, unit.port


class _BridgeWire:
    unavailable = False
    refusal: HTTPException | None = None

    def __init__(self, transport: httpx2.ASGITransport | None = None):
        self.transport = transport

    async def observe(self, response: httpx2.Response) -> None:
        if self.transport is not None and response.request.method == "POST":
            if response.status_code in (401, 403):
                self.refusal = HTTPException(403, "Group route access refused")
            elif response.status_code in (404, 409):
                self.refusal = HTTPException(409, "Selected group cannot serve this Server")
        if response.request.method == "POST" and (
            response.is_redirect or response.status_code >= 500
        ):
            self.unavailable = True

    def http_client(self, *, headers=None, auth=None, timeout=None, follow_redirects=False):
        if self.transport is None:
            client = mcp_http.create_mcp_http_client(headers=headers, auth=auth, timeout=timeout)
        else:
            client = httpx2.AsyncClient(
                transport=self.transport, headers=headers, auth=auth, timeout=timeout,
            )
        # The SDK can follow same-origin 307/308 even with httpx redirects off.
        # The bridge's exact route needs no redirect, and following one could repeat a write.
        client.max_redirects = 0
        client.event_hooks.setdefault("response", []).append(self.observe)
        return client

    async def send_tool(self, session, call):
        self.unavailable = False
        try:
            # Send exactly once; the interactive driver may send additional tools/call requests.
            return await session.send_request(call, types.CallToolResult)
        except MCPError as exc:
            # The SDK can surface an HTTP redirect or failed HTTP hop as an MCPError.
            if self.unavailable and exc.code != types.REQUEST_TIMEOUT:
                raise ConnectionError("Bridge did not acknowledge the tool call") from exc
            raise

    def client(self, url: str, timeout: float, headers: dict[str, str]) -> Client:
        transport = mcp_http.StreamableHttpTransport(
            url, headers=headers, httpx_client_factory=self.http_client,
        )
        return Client(transport, timeout=timeout)


def _bridge_url(unit) -> str:
    return f"http://{unit.host}:{unit.port}/mcp"


def _upstream_name(tool: types.Tool, prefix: str = "") -> str:
    identity = (tool.meta or {}).get(UPSTREAM_META_KEY)
    if isinstance(identity, dict) and isinstance(identity.get("name"), str):
        return identity["name"]
    return tool.name.removeprefix(prefix)


def _choose_tool(
    tools: list[types.Tool], server: Server, name: str, upstream_name: str | None = None,
    *, prefix: str = "",
) -> types.Tool | None:
    listed = [tool for tool in tools if tool.name == prefix + name]
    if listed:
        if len(listed) == 1 and (upstream_name is None or _upstream_name(listed[0], prefix) == upstream_name):
            return listed[0]
        return None
    if upstream_name is not None:
        override = (server.tool_overrides or {}).get(upstream_name) or {}
        if name in (override.get("aliases") or ()):
            expected = override.get("name") or upstream_name
            matches = [
                tool for tool in tools
                if tool.name == prefix + expected and _upstream_name(tool, prefix) == upstream_name
            ]
            if len(matches) == 1:
                return matches[0]
    return None


@router.get("")
def list_cases(server_id: str, caller: Caller) -> list[CaseView]:
    with Session(get_engine()) as session:
        server = _visible(session, server_id, caller)
        rows = session.exec(select(SavedPlaygroundCase).where(
            SavedPlaygroundCase.server_id == server.id, SavedPlaygroundCase.owner_id == server.owner_id,
        )).all()
        return sorted((_view(row) for row in rows), key=lambda case: (case.label.casefold(), case.id))


@router.delete("/{case_id}", status_code=204)
def delete_case(server_id: str, case_id: UUID, caller: Caller):
    with config_write_lock(), Session(get_engine()) as session:
        server = _visible(session, server_id, caller)
        row = session.get(SavedPlaygroundCase, (server.id, str(case_id)))
        if row is None or row.owner_id != server.owner_id:
            return
        if row.pending_run_id:
            raise HTTPException(status_code=409, detail="reconcile the prior run before deleting")
        session.delete(row)
        session.commit()


@router.get("/{case_id}")
def get_case(server_id: str, case_id: UUID, caller: Caller) -> CaseView:
    with Session(get_engine()) as session:
        return _view(_case(session, _visible(session, server_id, caller), case_id))


async def _discover_tools(
    request: Request, server: Server, token: str | None, activation, timeout: float,
) -> list[types.Tool] | None:
    supervisor = request.app.state.supervisor
    try:
        async with asyncio.timeout(timeout):
            headers = await _direct_headers(request, server, token)
            supervisor.request_started(server.id)
            try:
                async with _BridgeWire().client(_bridge_url(activation[0]), timeout, headers) as client:
                    return await complete_tools(client, cache_mode="bypass")
            finally:
                supervisor.request_finished(server.id)
    except TimeoutError as exc:
        raise HTTPException(status_code=504, detail="tool discovery timed out") from exc
    except MCPError as exc:
        if incomplete_listing(exc):
            return None
        raise HTTPException(status_code=502, detail="tool discovery failed") from exc
    except (httpx2.HTTPError, OSError, RuntimeError, ValidationError) as exc:
        raise HTTPException(status_code=502, detail="tool discovery failed") from exc


def _current_discovery(request: Request, current: Server, server: Server, activation) -> None:
    if (
        current.owner_generation != server.owner_generation
        or _target_snapshot(current) != _target_snapshot(server)
        or _running_unit(request, current) != activation
    ):
        raise HTTPException(status_code=409, detail="Server changed during discovery")


def _contract_provenance(server: Server, activation, observed_at: float) -> contracts.Provenance:
    return contracts.Provenance(
        route=_route(server), observed_at=observed_at, config_revision=server.config_hash,
        activation_started_at=getattr(activation[0].startup_status, "activation_started_at", None),
    )


async def _contract_scope(request: Request, server: Server, caller: Principal, token: str | None) -> str:
    with Session(get_engine()) as session:
        current = refresh(session, caller)
        provider = resolve(server, default_auth_provider(session)).name
    if current is None:
        raise HTTPException(status_code=401, detail="control-plane auth required")
    upstream_token = await ServerTokenStorage(server.id).get_tokens() if server.oauth else None
    protected = provider != "none" or server.runner == BUILTIN_RUNNER
    return contracts.scope_fingerprint(get_settings().data_dir, {
        "caller": [current.user_id, current.role, current.token_id, current.session_id,
                   current.identity, current.name if current.user_id is None else None],
        "audience": request.headers.get("host"),
        "provider": provider,
        "direct_credential": (token or request.headers.get("authorization")) if protected else None,
        "access_assertion": request.headers.get(cf_access.HEADER) if protected else None,
        "upstream": [server.runner, server.command, server.args, server.env, server.oauth,
                     upstream_token.access_token if upstream_token is not None else None],
    })


async def _observe_contracts(
    request: Request, server: Server, caller: Principal, token: str | None, activation, timeout: float,
) -> tuple[list[types.Tool] | None, contracts.Provenance, str]:
    observed = _contract_provenance(server, activation, time.time())
    scope = await _contract_scope(request, server, caller, token)
    tools = await _discover_tools(request, server, token, activation, timeout)
    await _direct_headers(request, server, token)
    if scope != await _contract_scope(request, server, caller, token):
        raise HTTPException(status_code=409, detail="Discovery caller changed")
    return tools, observed, scope


def _group_mounts(session: Session, request: Request, server: Server, caller: Principal) -> list[str] | None:
    # Group topology is admin-visible. Use live mounts, which already apply
    # direct exposure and the group hub's auth downgrade protection.
    current = refresh(session, caller)
    if current is None or not current.is_admin:
        return None
    hub = request.app.state.groups
    mounted = []
    for name, members in group_registry.read(session).items():
        configured = (
            server.runner != BUILTIN_RUNNER if members == group_registry.WILDCARD else server.id in members
        )
        if not configured:
            continue
        if hub.app_for(name) is None:
            return None  # A failed or not-yet-built group cannot prove absence.
        if hub.mounted_members(name).get(server.slug) == server.id:
            mounted.append(name)
    return sorted(mounted)


@router.post("/contract-check")
async def check_contracts(
    server_id: str, request: Request, caller: Caller, direct_token: VerificationToken = None,
) -> dict[str, dict[str, contracts.CaseComparison]]:
    with Session(get_engine()) as session:
        server = _visible(session, server_id, caller)
    activation = _running_unit(request, server)
    tools, observed, scope = await _observe_contracts(request, server, caller, direct_token, activation, 15)
    with Session(get_engine()) as session:
        current = _visible(session, server_id, caller)
        _current_discovery(request, current, server, activation)
        groups = _group_mounts(session, request, current, caller)
        rows = session.exec(select(SavedPlaygroundCase).where(
            SavedPlaygroundCase.server_id == server_id, SavedPlaygroundCase.owner_id == server.owner_id,
        )).all()
    cases = {}
    by_upstream = {_upstream_name(tool): tool for tool in tools or ()}
    listed_names = {tool.name for tool in tools or ()}
    overrides = server.tool_overrides or {}
    now = time.time()
    for row in rows:
        baseline = row.contract_snapshot
        if tools is None:
            cases[row.id] = contracts.CaseComparison(
                status="unknown", upstream_name=row.upstream_name, reason="incomplete_discovery",
            )
            continue
        if baseline is None:
            cases[row.id] = contracts.CaseComparison(
                status="unknown", upstream_name=row.upstream_name, reason="no_baseline",
            )
            continue
        if row.route != observed.route or not contracts.is_fresh(baseline["provenance"], now):
            cases[row.id] = contracts.CaseComparison(
                status="unknown", upstream_name=row.upstream_name,
                reason="route_changed" if row.route != observed.route else "expired_baseline",
            )
            continue
        if baseline["scope"] != scope:
            cases[row.id] = contracts.CaseComparison(
                status="unknown", upstream_name=row.upstream_name, reason="caller_changed",
            )
            continue
        tool = by_upstream.get(row.upstream_name)
        effective = contracts.snapshot(tool, row.upstream_name, listed_names, overrides, server.slug, groups)
        comparison = contracts.compare(
            baseline["contract"], effective, row.upstream_name, row.definition["tool_name"],
        )
        comparison.baseline = contracts.Provenance.model_validate(baseline["provenance"])
        comparison.current = observed.model_copy(update={"contract_revision": contracts.revision(effective)})
        cases[row.id] = comparison
    return {"cases": cases}


@router.put("/{case_id}")
async def save_case(
    server_id: str, case_id: UUID, payload: CaseInput, request: Request, caller: Caller,
    direct_token: VerificationToken = None,
) -> CaseView:
    with Session(get_engine()) as session:
        server = _visible(session, server_id, caller)
    activation = _running_unit(request, server)
    tools, observed, scope = await _observe_contracts(
        request, server, caller, direct_token, activation, payload.timeout_s,
    )
    if tools is None:
        raise HTTPException(status_code=502, detail="tool discovery was incomplete")
    with Session(get_engine()) as session:
        groups = _group_mounts(session, request, server, caller)
        previous = session.get(SavedPlaygroundCase, (server_id, str(case_id)))
        upstream_name = (
            previous.upstream_name
            if previous is not None and previous.owner_id == server.owner_id
            and previous.definition["tool_name"] == payload.tool_name
            else None
        )
    tool = _choose_tool(tools, server, payload.tool_name, upstream_name)
    if tool is None:
        raise HTTPException(status_code=404, detail="tool is not exposed")
    contract = contracts.snapshot(
        tool, _upstream_name(tool), {item.name for item in tools}, server.tool_overrides or {},
        server.slug, groups,
    )
    observed.contract_revision = contracts.revision(contract)

    def persist() -> CaseView:
        with config_write_lock(), Session(get_engine()) as session:
            current = _visible(session, server_id, caller)
            _current_discovery(request, current, server, activation)
            existing = session.get(SavedPlaygroundCase, (server_id, str(case_id)))
            if existing is not None and existing.owner_id == server.owner_id and existing.pending_run_id:
                raise HTTPException(status_code=409, detail="reconcile the prior run before editing")
            definition = payload.model_dump(mode="json")
            if (
                existing is not None and existing.owner_id == server.owner_id
                and existing.contract_snapshot is not None
                and contracts.is_fresh(existing.contract_snapshot["provenance"], time.time())
                and existing.route == _route(server) and json.dumps(existing.definition, sort_keys=True) == json.dumps(definition, sort_keys=True)
            ):
                return _view(existing)
            row = session.merge(SavedPlaygroundCase(
                server_id=server_id, id=str(case_id), owner_id=server.owner_id,
                route=_route(server), upstream_name=_upstream_name(tool),
                contract_revision=observed.contract_revision,
                contract_snapshot={
                    "contract": contract, "provenance": observed.model_dump(mode="json"), "scope": scope,
                },
                definition=definition,
            ))
            result = _view(row)
            session.commit()
            return result

    return await run_in_threadpool(persist)


def _valid(schema: dict, value: JsonValue) -> bool:
    # Resolve local references only. A remote contract must never make the gateway
    # retrieve arbitrary URLs during verification.
    validator = validator_for(schema, default=Draft202012Validator)
    try:
        validator.check_schema(schema)
        return validator(schema, registry=Registry()).is_valid(value)
    except (SchemaError, Unresolvable, RecursionError):
        return False


def _assertion_matches(result: JsonValue, assertion: Assertion) -> bool:
    current = result
    if assertion.pointer:
        for escaped in assertion.pointer.split("/")[1:]:
            part = escaped.replace("~1", "/").replace("~0", "~")
            if isinstance(current, dict) and part in current:
                current = current[part]
            elif (
                isinstance(current, list) and part.isascii() and part.isdecimal()
                and (part == "0" or not part.startswith("0")) and int(part) < len(current)
            ):
                current = current[int(part)]
            else:
                return False
    return Draft202012Validator({"const": assertion.equals}).is_valid(current)


def _claim_run(
    server: Server, case: CaseView, caller: Principal, attempt: str,
    deadline: float, reconcile_after: float,
) -> None:
    with config_write_lock(), Session(get_engine()) as session:
        current = _visible(session, server.id, caller)
        row = _case(session, current, case.id)
        if row.pending_run_id:
            raise HTTPException(status_code=409, detail="a prior run is pending or needs reconciliation")
        if (
            _target_snapshot(current) != _target_snapshot(server)
            or _view(row).model_dump_json() != case.model_dump_json()
        ):
            raise HTTPException(status_code=409, detail="target or case changed before dispatch")
        if time.monotonic() >= deadline:
            raise TimeoutError
        row.pending_run_id = attempt
        row.reconcile_after = reconcile_after
        session.commit()


def _clear_run(server_id: str, case_id: UUID, attempt: str) -> None:
    with config_write_lock(), Session(get_engine()) as session:
        row = session.get(SavedPlaygroundCase, (server_id, str(case_id)))
        if row is not None and row.pending_run_id == attempt:
            row.pending_run_id = None
            row.reconcile_after = None
            session.commit()


@router.post("/{case_id}/reconcile/{attempt_id}", status_code=204)
def reconcile_run(server_id: str, case_id: UUID, attempt_id: UUID, caller: Caller):
    with config_write_lock(), Session(get_engine()) as session:
        row = _case(session, _visible(session, server_id, caller), case_id)
        if row.pending_run_id is None:
            return
        if row.pending_run_id != str(attempt_id) or time.time() < row.reconcile_after:
            raise HTTPException(status_code=409, detail="the requested run cannot be reconciled yet")
        row.pending_run_id = None
        row.reconcile_after = None
        session.commit()


@router.post("/{case_id}/run")
async def run_case(
    server_id: str, case_id: UUID, request: Request, caller: Caller, token: VerificationToken = None,
    group: Annotated[str | None, Query(min_length=1)] = None,
    preview_id: str | None = None,
) -> RunResult:
    source, case, server, rehearsal_id = await run_in_threadpool(
        _prepare_run, caller, server_id, case_id, preview_id
    )
    if case.route != _route(source):
        return _failure("target", detail="Saved route has changed")
    result = await _execute_case(request, caller, source, server, case, token, group)
    if rehearsal_id and result.status == "passed" and group == case.publication_group:
        await run_in_threadpool(
            _record_pass, caller, source, case, server, preview_id, rehearsal_id, result.target.route
        )
    return result


def _prepare_run(caller, server_id, case_id, preview_id):
    with config_write_lock(), Session(get_engine(), expire_on_commit=False) as session:
        source = _visible(session, server_id, caller)
        case = _view(_case(session, source, case_id))
        if case.pending_run_id:
            raise HTTPException(status_code=409, detail="a prior run is pending or needs reconciliation")
        server, rehearsal_id = (
            rehearsal.begin(session, caller, source, case, preview_id)
            if preview_id and case.route == _route(source) else (source, None)
        )
        return source, case, server, rehearsal_id


def _record_pass(caller, source, case, server, preview_id, rehearsal_id, route):
    with config_write_lock(), Session(get_engine()) as session:
        fresh = refresh(session, caller)
        if fresh is None:
            # Do not trigger browser credential refresh and replay after dispatch.
            raise HTTPException(404, "Saved case unavailable")
        current = policy.require_visible_server(fresh, repo.get_server(session, server.id))
        owner = policy.require_visible_server(fresh, repo.get_server(session, source.id))
        receipt = session.get(RehearsalEvidence, (source.id, str(case.id), preview_id))
        if (
            _target_snapshot(current) != _target_snapshot(server)
            or _target_snapshot(owner) != _target_snapshot(source)
            or _view(_case(session, owner, case.id)) != case
            or not receipt or receipt.attempt != rehearsal_id
        ):
            raise HTTPException(409, "Rehearsal target or case changed")
        receipt.route = route
        session.commit()


async def _execute_case(request, caller, source, server, case, token, group):
    server_id = server.id
    case_id = case.id
    supervisor = request.app.state.supervisor
    attempt = None
    target = None
    terminal = False
    deadline = time.monotonic() + case.timeout_s
    reconcile_after = time.time() + case.timeout_s
    activation = _running_unit(request, server)
    prefix = ""
    route = _route(server)
    url = _bridge_url(activation[0])
    wire = _BridgeWire()
    if group is not None:
        if slugify(group) != group:
            raise HTTPException(422, "Invalid group name")
        prefix = f"{server.slug}_"
        route = f"/g/{group}/mcp"
        url = f"{request.scope['scheme']}://verification.internal{route}"

        hub = request.app.state.groups
        endpoint = activation[0].host, activation[2]

        def guard() -> None:
            # The registry can change before the hub finishes resyncing.
            with Session(get_engine()) as session:
                current = _visible(session, server_id, caller)
                default = default_auth_provider(session)
                effective = default if current.auth_provider == "inherit" else current.auth_provider
                members = group_registry.resolve(session, group)
                if (
                    _target_snapshot(current) != _target_snapshot(server)
                    or _running_unit(request, current) != activation
                    or not current.mcp_http or effective not in ("none", default)
                    or members is None or server_id not in members
                    or hub.mounted_endpoint(group, server.slug, server_id) != endpoint
                ):
                    raise HTTPException(409, "Selected group cannot serve this Server")

        async def selected_route(scope, receive, send):
            # Carry the original peer into /g so its normal edge policy applies.
            scope[VERIFICATION_GUARD] = VerificationDispatch(guard, budget)
            await request.app(scope, receive, send)

        peer = tuple(request.client) if request.client else ("", 0)
        wire = _BridgeWire(httpx2.ASGITransport(app=selected_route, client=peer))
    try:
        async with asyncio.timeout(case.timeout_s) as budget:
            if group is None:
                headers = await _direct_headers(request, server, token)
            else:
                forwarded = {"host", "origin", "authorization", cf_access.HEADER, "x-forwarded-proto"}
                headers = {
                    key.decode(): value.decode("latin-1")
                    for key, value in _verification_headers(request, token)
                    if key.decode() in forwarded
                }
            supervisor.request_started(server_id)
            try:
                async with wire.client(url, case.timeout_s, headers) as client:
                    tools = await client.list_tools()
                    tool = _choose_tool(tools, server, case.tool_name, case.upstream_name, prefix=prefix)
                    if tool is None:
                        return _failure("target", detail="Saved name does not reach the recorded tool")
                    target = RunTarget(
                        route=route, server_id=server_id, server_slug=server.slug,
                        tool_name=prefix + case.tool_name, upstream_name=case.upstream_name,
                    )
                    if not _valid(tool.input_schema, case.arguments):
                        return _failure("schema", detail="Input schema validation failed", target=target)
                    # Recheck the data-plane policy after discovery, before any tool
                    # dispatch. The claim also rechecks current Server and case ownership.
                    attempt = str(uuid4())
                    await run_in_threadpool(_claim_run, source, case, caller, attempt, deadline, reconcile_after)
                    terminal = True  # No tool request has been sent at this point.
                    if group is None:
                        await _direct_headers(request, server, token)
                    if _running_unit(request, server) != activation:
                        return _failure("target", detail="Server activation changed before dispatch")
                    with Session(get_engine()) as session:
                        current = _visible(session, server_id, caller)
                        if _target_snapshot(current) != _target_snapshot(server):
                            return _failure("target", detail="Server changed before dispatch")
                    terminal = False
                    call = types.CallToolRequest(params=types.CallToolRequestParams(
                        name=target.tool_name, arguments=case.arguments,
                    ))
                    if group is None:
                        result = await observe(
                            server.id, server.owner_id, target.tool_name, "verification",
                            wire.send_tool(client.session, call),
                            owner_generation=server.owner_generation, deadline=budget,
                        )
                    else:
                        result = await wire.send_tool(client.session, call)
                    terminal = True
            finally:
                supervisor.request_finished(server_id)
    except TimeoutError:
        return _failure("deadline", unknown=attempt is not None and not terminal, target=target)
    except MCPError as exc:
        if exc.code == types.REQUEST_TIMEOUT:
            return _failure("deadline", unknown=attempt is not None and not terminal, target=target)
        if wire.unavailable or exc.code == types.CONNECTION_CLOSED:
            return _failure("transport", unknown=attempt is not None and not terminal, target=target)
        terminal = exc.code in (types.METHOD_NOT_FOUND, types.INVALID_PARAMS)
        return _failure("protocol", unknown=attempt is not None and not terminal, target=target)
    except ValidationError:
        return _failure("protocol", unknown=attempt is not None and not terminal, target=target)
    except (httpx2.HTTPError, OSError, RuntimeError):
        return _failure("transport", unknown=attempt is not None and not terminal, target=target)
    finally:
        if wire.refusal is not None:
            terminal = True  # The group edge refused before forwarding to MCP.
        if attempt is not None:
            if terminal:
                await run_in_threadpool(_clear_run, source.id, case_id, attempt)
            with Session(get_engine()) as session:
                current = repo.get_server(session, server_id)
                fresh = refresh(session, caller)
                # A post-dispatch refusal must not trigger the dashboard's
                # automatic Sign-in session refresh and retry on 401.
                if (
                    fresh is None or current is None or current.owner_id != server.owner_id
                    or current.owner_generation != server.owner_generation
                    or not policy.can_view_server(fresh, current)
                ):
                    raise HTTPException(status_code=404, detail="saved case not found")
        if wire.refusal is not None:
            raise wire.refusal
    if result.is_error:
        return _failure("tool", target=target)
    if tool.output_schema is not None and (
        result.structured_content is None or not _valid(tool.output_schema, result.structured_content)
    ):
        return _failure("schema", detail="Output schema validation failed", target=target)
    document = result.model_dump(mode="json", by_alias=True, exclude_none=True)
    for assertion in case.assertions:
        if not _assertion_matches(document, assertion):
            return _failure("assertion", pointer=assertion.pointer, target=target)
    return RunResult(status="passed", target=target)
