"""Bounded, credential-free discovery on the selected generation of the direct route."""

from __future__ import annotations

import asyncio
import hashlib
import json
from time import monotonic

import httpx
from fastapi import HTTPException, Request
from mcp import types
from sqlmodel import Session
from starlette.responses import Response

from app import __version__
from app.account_setup.lifecycle import check_transfer
from app.account_setup.runtime import profile_key
from app.auth.policy import require_visible_server
from app.auth.principal import refresh
from app.db import get_engine, repo
from app.db.models import utcnow
from app.registry.settings import default_auth_provider

VERSION = "2026-07-28"
MAX_BYTES = 256 * 1024
STAGES = ("configuration", "activation", "bridge", "route", "protocol", "discovery")


class Observation:
    def __init__(self):
        self.stages = {
            name: {
                "stage": name,
                "status": "skipped",
                "reason": "prerequisite_not_met",
                "evidence": "An earlier stage prevented this check.",
                "remedy": None,
                "elapsed_ms": 0,
            }
            for name in STAGES
        }

    def record(self, name, status, reason, evidence, remedy=None, *, since=None):
        self.stages[name].update(
            status=status,
            reason=reason,
            evidence=evidence,
            remedy=remedy,
            elapsed_ms=round((monotonic() - since) * 1000) if since else 0,
        )


def visible_now(session, principal, server_id):
    caller = refresh(session, principal)
    if caller is None:
        raise HTTPException(401, "Control credential expired.")
    return require_visible_server(caller, repo.get_server(session, server_id))


class Probe:
    """Only the in-process diagnostic request can carry this ASGI scope object."""

    def __init__(self, server, unit, principal, observation):
        self.server = server
        self.unit = unit
        self.pid = unit.pid
        self.endpoint = (unit.host, unit.port)
        self.principal = principal
        self.observation = observation
        self.dispatched = False

    def guard(self, request) -> int:
        """Reauthorize using current rows and the generation selected at inspection."""
        sup = request.app.state.supervisor
        with Session(get_engine()) as session:
            row = visible_now(session, self.principal, self.server.id)
            same_run = (
                row.enabled
                and row.owner_id == self.server.owner_id
                and row.slug == self.server.slug
                and row.config_hash == self.server.config_hash
                and sup.unit(row.id) is self.unit
                and self.unit.pid == self.pid
                and not sup.is_idle(row.id)
                and sup.activation_requested_at(row.id) is None
                and sup.endpoint(row.slug) == self.endpoint
            )
            if not same_run:
                return 409
            provider = row.auth_provider
            if provider == "inherit":
                provider = default_auth_provider(session)
            return 200 if provider == "none" else 401

    async def dispatch(self, request: Request):
        # enforce() has run. Recheck after the last body/auth await, before the send.
        body = await request.body()
        status = self.guard(request)
        if status != 200:
            return Response(status_code=status)
        if profile_key(self.server):
            # This in-process control-plane probe can only inspect discovery. A
            # personal read always goes through the regular owner credential gate.
            if json.loads(body).get("method") not in {"server/discover", "tools/list"}:
                return Response(status_code=403)
            check_transfer(self.server.id)
        self.dispatched = True
        started = monotonic()
        self.observation.record(
            "route", "pass", "route_authorized",
            "Control-plane discovery accepted." if profile_key(self.server) else "Anonymous direct request accepted."
        )
        host, port = self.endpoint
        headers = {
            key: request.headers[key]
            for key in ("accept", "content-type", "mcp-method", "mcp-protocol-version")
        }
        headers["accept-encoding"] = "identity"
        outgoing = httpx.Request("POST", f"http://{host}:{port}/mcp", content=body, headers=headers)
        upstream = await request.app.state.http.send(outgoing, stream=True)
        try:
            self.observation.record(
                "bridge", "pass", "bridge_reachable", "Bridge returned an HTTP response.", since=started
            )
            content = bytearray()
            async for chunk in upstream.aiter_raw():
                if len(content) + len(chunk) > MAX_BYTES:
                    raise ProbeLimit
                content.extend(chunk)
            return Response(
                bytes(content),
                status_code=upstream.status_code,
                media_type=upstream.headers.get("content-type"),
            )
        finally:
            await upstream.aclose()


class ProbeLimit(Exception):
    pass


class MethodUnsupported(Exception):
    pass


def _result(response):
    if response.headers.get("content-type", "").startswith("text/event-stream"):
        messages = (
            json.loads(line[5:])
            for line in response.text.splitlines()
            if line.startswith("data:") and line[5:].strip()
        )
    else:
        messages = (response.json(),)
    for message in messages:
        if isinstance(message, dict) and message.get("jsonrpc") == "2.0" and message.get("id") == 1:
            error = message.get("error")
            if isinstance(error, dict) and error.get("code") == -32601:
                raise MethodUnsupported
            if "error" in message:
                raise ValueError("RPC error")
            response.raise_for_status()
            return message["result"]
    raise ValueError("Missing RPC response")


async def _discover(request, report, probe):
    async def selected_route(scope, receive, send):
        scope["mcpe.diagnostic"] = probe
        await request.app(scope, receive, send)

    peer = tuple(request.client) if request.client else ("", 0)
    transport = httpx.ASGITransport(app=selected_route, client=peer)
    headers = {k: request.headers[k] for k in ("host", "origin") if k in request.headers}
    headers.update({"accept": "application/json, text/event-stream", "mcp-protocol-version": VERSION})
    meta = {
        "io.modelcontextprotocol/protocolVersion": VERSION,
        "io.modelcontextprotocol/clientInfo": {"name": "mcpelevator", "version": __version__},
        "io.modelcontextprotocol/clientCapabilities": {},
    }
    stage = "protocol"
    obs = probe.observation
    started = monotonic()
    try:
        async with (
            asyncio.timeout(8),
            httpx.AsyncClient(
                transport=transport, base_url="http://mcpelevator", headers=headers
            ) as client,
        ):
            for method in ("server/discover", "tools/list"):
                stage = "protocol" if method == "server/discover" else "discovery"
                started = monotonic()
                probe.dispatched = False
                response = await client.post(
                    report["route"],
                    headers={"mcp-method": method},
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": method,
                        "params": {"_meta": meta},
                    },
                )
                guard = probe.guard(request)
                if guard == 409:
                    obs.record(
                        stage,
                        "skipped",
                        "generation_changed",
                        "The selected run changed.",
                        "Check again when the Server is running.",
                        since=started,
                    )
                    return
                if guard == 401 or (response.status_code in (401, 403) and not probe.dispatched):
                    obs.record(
                        "route",
                        "unknown",
                        "client_authentication_untested",
                        "The direct route refused the credential-free probe.",
                        "Check from your client using its own credential.",
                        since=started,
                    )
                    return
                result = _result(response)
                if not isinstance(result, dict):
                    raise TypeError("Missing MCP result object")
                if result.get("resultType", "complete") != "complete":
                    obs.record(
                        stage,
                        "unknown",
                        "incomplete_response",
                        "The route returned an intermediate MCP result.",
                        "Inspect the exchange in your MCP client.",
                        since=started,
                    )
                    return
                if stage == "protocol":
                    protocol = types.DiscoverResult.model_validate(result)
                    if VERSION not in protocol.supported_versions:
                        obs.record(
                            stage,
                            "unsupported",
                            "unsupported_revision",
                            "The bridge did not advertise the probed revision.",
                            "Check the protocol versions supported by your client.",
                            since=started,
                        )
                        return
                    report["protocol_revision"] = VERSION
                    obs.record(stage, "pass", "revision_supported", VERSION, since=started)
                    if protocol.capabilities.tools is None:
                        obs.record(
                            "discovery",
                            "unsupported",
                            "tools_not_advertised",
                            "The Server did not advertise tools.",
                        )
                        return
                else:
                    listing = types.ListToolsResult.model_validate(result)
                    count = len(listing.tools)
                    noun = "tool" if count == 1 else "tools"
                    obs.record(
                        stage,
                        "pass",
                        "tools_listed",
                        f"{count} {noun} on the first page.",
                        since=started,
                    )
    except (TimeoutError, httpx.TransportError):
        if obs.stages["bridge"]["status"] != "pass" and obs.stages["route"]["status"] == "pass":
            stage = "bridge"
        obs.record(
            stage,
            "fail",
            "transport_failed",
            "The probe could not complete the request.",
            "Check bridge availability and the Server's upstream connection.",
            since=started,
        )
    except MethodUnsupported:
        obs.record(
            stage,
            "unsupported",
            "method_not_supported",
            f"The route does not implement {method} for MCP {VERSION}.",
            "Check the protocol revision used by your client.",
            since=started,
        )
    except ProbeLimit:
        obs.record(
            stage,
            "unknown",
            "response_limit",
            "Response exceeded the diagnostic byte limit.",
            "Inspect this route with your MCP client.",
            since=started,
        )
    except (ValueError, TypeError, KeyError, RecursionError, httpx.HTTPStatusError):
        obs.record(
            stage,
            "fail",
            f"{stage}_failed",
            "The route did not return a valid MCP result.",
            "Inspect the Server's activation log and upstream endpoint.",
            since=started,
        )


async def diagnose(request, server, principal, state):
    obs = Observation()
    unit = request.app.state.supervisor.unit(server.id)
    route = f"/s/{server.slug}/mcp"
    report = {
        "server_id": server.id,
        "runner": server.runner,
        "route": route,
        "checked_at": utcnow(),
        "configuration_fingerprint": server.config_hash,
        "generation": None,
        "probe_location": "gateway",
        "caller_role": principal.role,
        "route_credential": "control-plane discovery" if profile_key(server) else "anonymous",
        "protocol_revision": None,
        "stages": list(obs.stages.values()),
    }
    obs.record("configuration", "pass", "direct_route_configured", "Direct MCP endpoint configured.")
    if not server.mcp_http:
        obs.record(
            "configuration",
            "fail",
            "mcp_http_disabled",
            "MCP HTTP exposure is disabled.",
            "Enable the Server's MCP HTTP transport.",
        )
    if state != "running" or unit is None or not unit.pid:
        failed = state in ("failed", "unhealthy")
        obs.record(
            "activation",
            "fail" if failed else "skipped",
            f"server_{state}",
            f"Observed Server state: {state}.",
            "Inspect the activation log." if failed else "Check again after activation.",
        )
        return report
    obs.record("activation", "pass", "server_running", "Supervisor observed a running bridge.")
    # Stable across checks of this process, different across startup attempts.
    generation = f"{server.id}/{unit.pid}/{unit.port}/{getattr(unit, '_activation_started_at', '')}"
    report["generation"] = hashlib.sha256(generation.encode()).hexdigest()[:20]
    if server.mcp_http and not server.oauth:
        await _discover(request, report, Probe(server, unit, principal, obs))
    elif server.oauth:
        obs.record(
            "discovery",
            "skipped",
            "oauth_refresh_possible",
            "Discovery could refresh the upstream OAuth credential.",
            "Verify this connection explicitly from your client.",
        )
    return report
