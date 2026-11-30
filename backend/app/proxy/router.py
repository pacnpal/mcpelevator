"""SSE-safe reverse proxy: /s/<slug>/{mcp,rest/*} -> the server's loopback bridge.

This is also the single auth + (later) Host/Origin enforcement chokepoint. The
response is streamed, never buffered, so Streamable HTTP / SSE works: we forward
the request body (small JSON-RPC), then relay the upstream response chunk-by-chunk
with ``X-Accel-Buffering: no`` and content-encoding stripped.

Every proxied request also feeds the supervisor's idle bookkeeping: traffic marks
the server active, and a request for a quiesced ("idle") server WAKES it — the
proxy holds the request until the bridge is ready (bounded by the same startup
timeout the activation itself gets) instead of bouncing the client with a 503.

It is likewise where per-server and per-tool USAGE is counted (``app.usage``):
the body is already buffered here, so naming the tool a request invoked costs a
dict increment and no extra I/O.
"""

from __future__ import annotations

import asyncio
import logging
import time

import httpx
from fastapi import APIRouter, HTTPException, Request
from sqlmodel import Session
from starlette.responses import Response, StreamingResponse
from starlette.types import Receive, Scope, Send

from app import usage
from app.plugins.notebook_revisions import EVENTS_DISPATCH
from app.account_setup.access import OWNER_HEADER, authorize_direct
from app.account_setup.runtime import profile_key
from app.auth.middleware import enforce
from app.auth.sign_in import BROWSER_HEADERS
from app.config import get_settings
from app.db import get_engine, repo
from app.db.models import BUILTIN_RUNNER
from app.outcomes import direct
from app.outcomes.rest import RestObservation
from app.runners.builtin import GROUP_HEADER, ORIGINAL_HOST_HEADER

logger = logging.getLogger(__name__)


class _RelayResponse(StreamingResponse):
    """A StreamingResponse that runs ``on_close`` once, however the response ends.

    Cleanup can't live in the body generator's ``finally``: when the client is already
    gone at response start, Starlette raises before it ever iterates the body, so the
    generator never starts and its ``finally`` never runs. That leaked the pooled
    upstream connection and the server's in-flight count for good."""

    def __init__(self, content, on_close, **kwargs) -> None:
        super().__init__(content, **kwargs)
        self._on_close = on_close

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            await self._on_close()

router = APIRouter()

# How often the wake path re-checks for the woken bridge's endpoint.
_WAKE_POLL_S = 0.25


async def _await_wake(sup, server_id: str, slug: str, timeout: float):
    """Wait for a just-woken server's endpoint, or ``None`` on timeout/failure.

    Bails out early when the activation lands terminally (failed) — waiting out the
    full window for a server that already gave up would just hang the client."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        endpoint = sup.endpoint(slug)
        if endpoint is not None:
            return endpoint
        unit = sup.unit(server_id)
        if unit is not None and unit.state == "failed" and unit.startup_status is None:
            return None
        await asyncio.sleep(_WAKE_POLL_S)
    return None

# hop-by-hop headers (RFC 7230) + ones the proxy must own
_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailers", "transfer-encoding", "upgrade", "host", "content-length",
}

_PROXY_METHODS = ["GET", "POST", "DELETE", "OPTIONS", "PUT", "PATCH"]


async def _dispatch(client, outgoing, server, route, rest_tool, started, activation_ms):
    """Open the upstream response and attach one observer to a dispatched call."""
    def begin():
        if route == "direct":
            return direct.begin(server, outgoing.content, started, activation_ms)
        if route == "rest":
            return RestObservation.start(server, rest_tool, None, started, activation_ms)
        return None

    try:
        upstream = await client.send(outgoing, stream=True)
    except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
        if route:
            direct.refused(server, activation_ms, route=route)
        raise
    except BaseException as exc:
        if observation := begin():
            observation.finish(direct.dispatch_failure(exc))
        raise
    # The REST mirror checks JSON shape and discovery before invoking the tool.
    if route == "rest" and upstream.status_code in (400, 401, 403, 404, 405):
        direct.refused(server, activation_ms, route=route)
        return upstream, None
    return upstream, begin()


@router.api_route("/s/{slug}/{path:path}", methods=_PROXY_METHODS)
async def proxy(slug: str, path: str, request: Request) -> Response:
    started = time.monotonic()
    with Session(get_engine()) as session:
        server = repo.get_server_by_slug(session, slug)
    if server is None:
        return Response("unknown server", status_code=404)

    # auth chokepoint (raises 401/403 if denied)
    # Internal diagnostic scope metadata never comes from a client header.
    direct_post = path == "mcp" and request.method == "POST" and not request.scope.get("mcpe.diagnostic")
    rest_target = usage.proxy_tools(request.method, path, b"") if path.startswith("rest/") else []
    refusal_route = "direct" if direct_post else "rest" if rest_target else None
    try:
        await enforce(request, server)
        if request.scope.get("mcpe.diagnostic") is None:
            authorize_direct(request, server)
        if server.runner == BUILTIN_RUNNER:
            from app.control_mcp import authorize_edge  # circular-import guard

            # Refuse a credential the control plane won't accept here, with a reason,
            # rather than letting the bridge fail initialize with an opaque -32603.
            authorize_edge(request)
    except HTTPException:
        if refusal_route:
            direct.refused(server, route=refusal_route)
        raise

    # Internal scope metadata can only be supplied by the in-process diagnostic.
    # It uses the same edge auth above, without entering wake or usage accounting.
    if probe := request.scope.get("mcpe.diagnostic"):
        return await probe.dispatch(request)

    if path == "mcp" and (observe := request.scope.get(EVENTS_DISPATCH)):
        return await observe(request)

    sup = request.app.state.supervisor
    # Only authenticated traffic counts as activity — an unauthorized probe must not
    # keep a server awake (enforce() above raises before we get here).
    sup.mark_activity(server.id)

    activation_ms = None
    endpoint = sup.endpoint(slug)
    if endpoint is None and (
        # Wake-on-request: the server was quiesced for inactivity. Hold the request
        # while the activation brings the bridge back (npx/uvx warm starts are
        # seconds; the bound matches one startup attempt's readiness window).
        sup.wake(server.id)
        # ...or an activation is ALREADY converging (a concurrent request's wake, an
        # operator start): the first wake's request clears the idle marker before
        # readiness, so a second request in that window must latch onto the same
        # activation instead of 503ing mid-cold-start.
        or (
            server.enabled
            and (
                sup.activation_requested_at(server.id) is not None
                or (
                    (unit := sup.unit(server.id)) is not None
                    and unit.state == "starting"
                )
            )
        )
    ):
        wake_started = time.monotonic()
        endpoint = await _await_wake(
            sup, server.id, slug, timeout=float(get_settings().start_timeout_s)
        )
        activation_ms = (time.monotonic() - wake_started) * 1000
    if endpoint is None:
        if refusal_route:
            direct.refused(server, activation_ms, route=refusal_route)
        return Response(
            "server not running", status_code=503, headers={"retry-after": "5"}
        )
    host, port = endpoint

    # REST attribution reads the exposure of the bridge that will actually serve this
    # request, not the ORM row. `rest_openapi` is part of config_hash, so a PATCH takes
    # effect only once the restart lands; until then the row is DESIRED state while the
    # live bridge still has the old surface. Reading the row across that window counts
    # the old bridge's 404 as a tool call when REST was just enabled, and files a call
    # it genuinely served as plain traffic when it was just disabled. The unit resolves
    # from the same slug `endpoint` did, so it is the one behind that host/port.
    serving = sup.unit_by_slug(slug)
    rest_enabled = bool(
        serving.exposure.get("rest_openapi")
        if serving is not None
        else server.rest_openapi
    )

    # Count the request as in flight from the moment a bridge is selected until
    # the response stream closes — covering the body read too, not just the
    # dispatch: a slow upload or a long-held Streamable-HTTP/SSE stream can each
    # outlast the idle window, and the sweep must not stop the bridge underneath
    # either. request_finished (in relay's finally, or the failure path here)
    # also restarts the idle clock, so the window is measured from stream close.
    sup.request_started(server.id)
    try:
        query = request.url.query
        target = f"http://{host}:{port}/{path}" + (f"?{query}" if query else "")
        body = await request.body()
        # The upload and wake can outlive a transfer, including reuse of a port.
        if (
            profile_key(server) or getattr(serving, "personal_account", False)
            or activation_ms is not None or serving is not sup.unit_by_slug(slug)
        ):
            with Session(get_engine()) as session:
                current = repo.get_server_by_slug(session, slug)
                if current is None or (current.id, current.owner_generation) != (server.id, server.owner_generation):
                    raise HTTPException(403, "Server ownership changed. Open a new connection.")
                authorize_direct(request, current)
                if sup.endpoint(slug) != endpoint or (
                    serving and getattr(serving, "personal_account", False)
                    and (not profile_key(current) or serving.id != current.id or serving.config_hash != current.config_hash)
                ):
                    raise HTTPException(409, "Server activation changed. Retry the request.")
        fwd_headers = {
            k: v for k, v in request.headers.items()
            # Both are ours to set: a client's copy would forge its address or pose
            # as a group request (and get group-prefixed prompt tool names). A Sign-in
            # session's cookie and CSRF header are the control plane's, never a bridge's.
            if k.lower() not in _HOP and k.lower() not in (ORIGINAL_HOST_HEADER, GROUP_HEADER, OWNER_HEADER)
            and k.lower() not in BROWSER_HEADERS
        }
        if server.runner == BUILTIN_RUNNER:
            fwd_headers[ORIGINAL_HOST_HEADER] = request.headers.get("host", "")

        client: httpx.AsyncClient = request.app.state.http
        outgoing = client.build_request(request.method, target, headers=fwd_headers, content=body)
        route = refusal_route if direct_post or rest_enabled else None
        upstream, observation = await _dispatch(
            client, outgoing, server, route, rest_target[0] if rest_target else None,
            started, activation_ms,
        )
    except BaseException:
        sup.request_finished(server.id)
        raise

    # Usage accounting: the request reached a running bridge and came back with a
    # response, so it counts — under the tool it invoked (MCP body or REST path),
    # else as plain traffic. In-memory only; the recorder's own task writes it.
    #
    # Guarded, and the guard is structural rather than a belt over the parser's own
    # promise: this sits between the upstream response opening and the relay that
    # closes it, so anything escaping here would leak that response AND leave the
    # server's in-flight count raised forever, quietly disabling idle quiescence for
    # it. Losing a count is the acceptable failure; losing the bridge is not.
    try:
        usage.record(
            server.id,
            usage.proxy_tools(request.method, path, body, rest_enabled=rest_enabled),
        )
    except Exception:
        logger.exception("usage accounting failed for %s", slug)

    resp_headers = {
        k: v for k, v in upstream.headers.items()
        if k.lower() not in _HOP and k.lower() != "content-encoding"
    }
    resp_headers["x-accel-buffering"] = "no"  # tell any outer proxy not to buffer SSE

    async def close() -> None:
        if observation is not None:
            observation.finish()
        try:
            await upstream.aclose()
        finally:
            sup.request_finished(server.id)

    return _RelayResponse(
        observation.relay(upstream) if observation is not None else upstream.aiter_raw(),
        close,
        status_code=upstream.status_code,
        headers=resp_headers,
        media_type=upstream.headers.get("content-type"),
    )
