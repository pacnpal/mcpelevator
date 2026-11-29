"""Gateway observations for one Server on a selected group route."""

import asyncio
import hashlib
from time import monotonic

import httpx
from fastapi import HTTPException
from mcp import types
from sqlmodel import Session, select

from app import __version__
from app.auth.principal import admin_now
from app.db import get_engine
from app.db.models import Server, utcnow
from app.diagnostics import (
    MAX_BYTES,
    VERSION,
    MethodUnsupported,
    Observation,
    ProbeLimit,
    _result,
    visible_now,
)
from app.groups import registry
from app.usage.attribution import split_namespaced


async def diagnose_group(request, server, principal, state, group, revision):
    with Session(get_engine()) as session:
        if not admin_now(session, principal):
            raise HTTPException(403, "admin role required")
        members = registry.resolve(session, group)
        if members is None:
            raise HTTPException(404, "group not found")

    obs = Observation()
    report = {
        "server_id": server.id,
        "runner": server.runner,
        "route": f"/g/{group}/mcp",
        "checked_at": utcnow(),
        "configuration_fingerprint": server.config_hash,
        "generation": None,
        "probe_location": "gateway",
        "caller_role": principal.role,
        "route_credential": "anonymous",
        "protocol_revision": None,
        "stages": list(obs.stages.values()),
    }

    if server.id not in members:
        obs.record(
            "configuration",
            "fail",
            "group_excluded",
            "This group does not include the selected Server.",
            "Select a group containing this Server or update its membership.",
        )
        return report
    obs.record("configuration", "pass", "group_member", "The group includes this Server.")
    if state != "running":
        obs.record(
            "activation",
            "fail" if state in ("failed", "unhealthy") else "skipped",
            f"server_{state}",
            f"Observed Server state: {state}.",
            "Check again when the Server is running.",
        )
        return report
    unit = request.app.state.supervisor.unit(server.id)
    generation = f"{server.id}/{unit.pid}/{unit.port}/{getattr(unit, '_activation_started_at', '')}"
    report["generation"] = hashlib.sha256(generation.encode()).hexdigest()[:20]
    obs.record("activation", "pass", "server_running", "Supervisor observed a running bridge.")
    obs.record(
        "bridge",
        "skipped",
        "group_route_only",
        "This request checks the group endpoint.",
        "Select the direct endpoint to check bridge reachability independently.",
    )
    hub = request.app.state.groups
    selected_app = hub.app_for(group)
    mounted = hub.mounted_members(group)
    if selected_app is not None and mounted.get(server.slug) != server.id:
        obs.record(
            "configuration",
            "fail",
            "group_excluded",
            "The running Server is excluded from this group endpoint.",
            "Check the Server’s MCP transport and the group’s authentication policy.",
        )
        return report
    with Session(get_engine()) as session:
        # tools/list fans out to every mounted member, including siblings.
        oauth = session.exec(
            select(Server.id).where(Server.id.in_(mounted.values()), Server.oauth)
        ).first()
    if oauth is not None:
        obs.record(
            "discovery",
            "skipped",
            "oauth_refresh_possible",
            "Listing this group's tools could refresh a member's upstream OAuth credential.",
            "Verify the group explicitly from your client.",
        )
        return report
    pid = unit.pid
    endpoint = (unit.host, unit.port)
    activation = getattr(unit, "_activation_started_at", None)
    sup = request.app.state.supervisor

    def current():
        with Session(get_engine()) as check:
            row = visible_now(check, principal, server.id)
            if not admin_now(check, principal):
                raise HTTPException(403, "admin role required")
            return (
                row.enabled
                and row.config_hash == server.config_hash
                and row.owner_id == server.owner_id
                and row.slug == server.slug
                and sup.unit(row.id) is unit
                and unit.pid == pid
                and getattr(unit, "_activation_started_at", None) == activation
                and not sup.is_idle(row.id)
                and sup.activation_requested_at(row.id) is None
                and sup.endpoint(row.slug) == endpoint
                and hub.app_for(group) is selected_app
                and hub.mounted_members(group) == mounted
            )

    stale = False
    try:
        await _discover(request, group, server, report, obs, revision, current)
    except (TimeoutError, httpx.TransportError):
        stage = "discovery" if report["protocol_revision"] else "route"
        obs.record(
            stage,
            "fail",
            "transport_failed",
            "The group probe could not finish.",
            "Check the group endpoint and its members' availability.",
        )
    except ProbeLimit:
        stage = "discovery" if report["protocol_revision"] else "protocol"
        obs.record(
            stage,
            "unknown",
            "response_limit",
            "Response exceeded the diagnostic byte limit.",
            "Inspect this route with your MCP client.",
        )
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code in (401, 403):
            obs.record(
                "route",
                "unknown",
                "client_authentication_untested",
                "The group route refused the anonymous request.",
                "Check this group from your client with its own credential.",
            )
        else:
            obs.record(
                "route",
                "fail",
                "group_unavailable",
                "The group route is unavailable.",
                "Check group availability and try again.",
            )
    except (ValueError, TypeError, KeyError, RecursionError):
        stage = "discovery" if report["protocol_revision"] else "protocol"
        obs.record(
            stage,
            "fail",
            f"{stage}_failed",
            "The group returned an invalid MCP response.",
            "Check the group endpoint with your MCP client.",
        )
    except MethodUnsupported:
        stage = "discovery" if report["protocol_revision"] else "protocol"
        obs.record(
            stage,
            "unsupported",
            "method_not_supported",
            f"The group does not implement the requested method for MCP {revision}.",
            "Check the protocol revision supported by your client.",
        )
    except StaleGroup:
        stale = True
    if not current() or stale:
        obs.record(
            "discovery",
            "skipped",
            "generation_changed",
            "The selected run or group changed.",
            "Check again when the Server is running in the group.",
        )
    return report


class StaleGroup(Exception):
    pass


async def _discover(request, group, server, report, obs, revision, current):
    async def selected(scope, receive, send):
        scope["mcpe.group_diagnostic"] = current
        size = 0

        async def bounded_send(message):
            nonlocal size
            if message["type"] == "http.response.body":
                size += len(message.get("body", b""))
                if size > MAX_BYTES:
                    raise ProbeLimit
            await send(message)

        await request.app(scope, receive, bounded_send)

    headers = {k: request.headers[k] for k in ("host", "origin") if k in request.headers}
    headers.update(
        {"accept": "application/json, text/event-stream", "mcp-protocol-version": revision}
    )
    peer = tuple(request.client) if request.client else ("", 0)
    meta = {
        "io.modelcontextprotocol/protocolVersion": VERSION,
        "io.modelcontextprotocol/clientInfo": {"name": "mcpelevator", "version": __version__},
        "io.modelcontextprotocol/clientCapabilities": {},
    }
    async with (
        asyncio.timeout(8),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=selected, client=peer),
            base_url="http://mcpelevator",
            headers=headers,
        ) as client,
    ):
        modern = revision == VERSION

        async def rpc(method, params=None, *, notification=False):
            message = {
                "jsonrpc": "2.0",
                "method": method,
                "params": params or ({"_meta": meta} if modern else {}),
            }
            if not notification:
                message["id"] = 1
            response = await client.post(
                report["route"],
                headers={"mcp-method": method} if modern else {},
                json=message,
            )

            if response.status_code in (401, 403, 503):
                response.raise_for_status()
            if response.status_code == 409:
                raise StaleGroup
            return response

        started = monotonic()
        hello = (
            None
            if modern
            else {
                "protocolVersion": revision,
                "clientInfo": {"name": "mcpelevator", "version": __version__},
                "capabilities": {},
            }
        )
        response = await rpc("server/discover" if modern else "initialize", hello)
        obs.record(
            "route", "pass", "route_authorized", "Anonymous group request accepted.", since=started
        )
        session_id = response.headers.get("mcp-session-id") if not modern else None
        if session_id:
            client.headers["mcp-session-id"] = session_id
        try:
            result = _result(response)
            if modern:
                protocol = types.DiscoverResult.model_validate(result)
                supported = revision in protocol.supported_versions
            else:
                protocol = types.InitializeResult.model_validate(result)
                supported = revision == protocol.protocol_version
            if not supported:
                obs.record(
                    "protocol",
                    "unsupported",
                    "unsupported_revision",
                    "The group did not negotiate the selected revision.",
                    "Check the revision used by your client.",
                    since=started,
                )
                return
            report["protocol_revision"] = revision
            obs.record("protocol", "pass", "revision_supported", revision, since=started)
            if not modern:
                (await rpc("notifications/initialized", notification=True)).raise_for_status()
            if protocol.capabilities.tools is None:
                obs.record(
                    "discovery",
                    "unsupported",
                    "tools_not_advertised",
                    "The group did not advertise tools.",
                    "Check the capabilities supported by this group endpoint.",
                )
                return
            started = monotonic()
            result = _result(await rpc("tools/list"))
            if isinstance(result, dict) and result.get("resultType", "complete") != "complete":
                obs.record(
                    "discovery",
                    "unknown",
                    "incomplete_response",
                    "The group returned an intermediate MCP result.",
                    "Inspect the exchange in your MCP client.",
                    since=started,
                )
                return
            listing = types.ListToolsResult.model_validate(result)
            mounted = request.app.state.groups.mounted_members(group)
            count = sum(
                1
                for tool in listing.tools
                if (match := split_namespaced(tool.name, mounted))
                and mounted[match[0]] == server.id
            )
            if not count:
                obs.record(
                    "discovery",
                    "unknown",
                    "no_member_tools_observed",
                    "The first group page contained no tools from the selected Server.",
                    "Inspect its direct endpoint and any remaining group pages.",
                    since=started,
                )
                return
            noun = "tool" if count == 1 else "tools"
            obs.record(
                "discovery",
                "pass",
                "tools_listed",
                f"{count} {noun} from {server.slug} on the first group page.",
                since=started,
            )
        finally:
            if session_id:
                async with asyncio.timeout(1):
                    await client.delete(report["route"])
