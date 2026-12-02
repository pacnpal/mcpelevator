"""Per-server bridge host — the child process that does the actual elevation.

One bridge host == one FastMCP proxy in front of one stdio MCP server, served over
Streamable HTTP at ``/mcp`` by its own uvicorn on a loopback port. Running each
server in its own process gives fault isolation (a hung/crashing server can't take
down the control plane or its peers) and a real PID/port for supervision.

The control plane resolves the runner -> a literal ProcessSpec, then launches this
module as a subprocess, passing the spec + port via environment variables:

    MCPE_BRIDGE_SPEC  JSON: {command, args, env, cwd, name, transport, mcp_http, rest_openapi,
                      serialize_client_requests, attach_stderr_on_error, ...}
    MCPE_BRIDGE_HOST  loopback host (default 127.0.0.1)
    MCPE_BRIDGE_PORT  port to listen on
    MCPE_BRIDGE_FD    optional: an inherited socket already listening on that port (the
                      supervisor holds it, so the port can't be taken before the bridge
                      starts; issue #302). Served instead of binding host:port.

``transport`` selects the upstream: ``stdio`` (spawn command/args),
``streamable-http`` / ``sse`` (front a remote URL; ``command`` is the URL and ``env``
is the upstream HTTP headers), or ``openapi`` (no MCP upstream: serve a REST API's
operations as tools, translated from the OpenAPI document at ``command`` — see
:mod:`app.bridge.openapi`), or ``graphql`` (serve a GraphQL API's query and mutation
fields as tools, from its schema; ``command`` is the endpoint — see
:mod:`app.bridge.graphql`).

Session isolation: the proxy serves each request from a fresh upstream client (no
cross-client context mixing). A remote upstream gets a fresh session per request; a
stdio child is kept alive, so its one connection — and its one ``initialize``
handshake — is shared across requests (see :class:`_HandshakeOnceProxyClient`). What
that shared child sends BACK (roots/sampling/elicitation requests, log and progress
notifications) can't be attributed to a caller by the connection alone, so it's routed
by :class:`_StdioRouting`: refused by default, or — with ``serialize_client_requests`` —
sent to the one caller the child is serving at the time.

When the spec sets ``rest_openapi``, the same app additionally serves each tool as
plain REST (``POST /rest/<tool>``, body = the tool's JSON arguments) plus a
generated ``GET /rest/openapi.json`` — so non-MCP clients (curl, automation, GPT
Actions) can call the server's tools through the identical auth/proxy path. See
:func:`build_rest_routes`.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import logging
import os
import re
import secrets
import select
import struct
import sys
import threading
import weakref
from collections.abc import Callable, Iterator, Sequence
from contextvars import ContextVar

import anyio
from fastmcp import Client, FastMCP
from fastmcp.client.transports import SSETransport, StdioTransport, StreamableHttpTransport
from fastmcp.client.elicitation import create_elicitation_callback
from fastmcp.client.sampling import create_sampling_callback
from fastmcp.exceptions import PromptError, ResourceError, ToolError
from fastmcp.server import create_proxy
from fastmcp.server.context import Context, _current_context
from fastmcp.server.dependencies import (
    FastMCPRequestContext,
    _current_server,
    fastmcp_request_ctx,
    get_context,
)
from fastmcp.server.middleware import Middleware
from fastmcp.server.providers.proxy import (
    ProxyClient,
    default_proxy_elicitation_handler,
    default_proxy_sampling_handler,
)
from fastmcp.server.transforms import ToolTransform
from fastmcp.tools import Tool
from fastmcp.prompts.base import InputRequiredPromptResult
from fastmcp.resources.base import InputRequiredResourceResult
from fastmcp.tools.base import InputRequiredToolResult, ToolResult
from fastmcp.tools.tool_transform import ToolTransformConfig
from fastmcp.utilities.timeout import normalize_timeout_to_seconds
from mcp import ClientSession
from mcp.shared.message import ServerMessageMetadata
from mcp.types import (
    INVALID_REQUEST,
    ClientCapabilities,
    CreateMessageRequest,
    CreateMessageResult,
    CreateMessageResultWithTools,
    ElicitationCapability,
    ElicitRequest,
    ElicitResult,
    ErrorData,
    InputRequiredResult,
    ListRootsRequest,
    ListRootsResult,
    Root,
    RootsCapability,
    SamplingCapability,
    TextContent,
)
from mcp_types.version import MODERN_PROTOCOL_VERSIONS

from app.bridge.discovery import complete_tools
from app.bridge.skills import DirectSkills, SkillDiscovery, negotiate_direct


async def _caller_roots(ctx) -> list[Root]:
    """The roots of the client behind ``ctx`` — or ``[]`` if it can't give any.

    Many MCP clients (Claude.ai, and anything that connects without declaring the
    ``roots`` capability) reject ``roots/list``, and an upstream server that asked then
    logs the rejection as a noisy, recurring::

        [FastMCP error] received error listing roots.
        McpError: MCP error -32603

    So the request is forwarded only when the client actually advertises roots support,
    and any failure degrades to an empty list — which is exactly what "no roots" means to
    the upstream server.
    """
    try:
        if not ctx.session.check_client_capability(
            ClientCapabilities(roots=RootsCapability())
        ):
            return []
        # ``Context.list_roots`` is gone in FastMCP 4 (server-initiated requests left the
        # modern protocol); the handshake-era relay goes through the session. Sent as
        # related to the caller's request, so it rides that request's open stream, the
        # way FastMCP relays sampling and elicitation. Unrelated, it would need the
        # session's standalone GET stream, which a client may not have open (yet).
        result = await ctx.session.send_request(
            ListRootsRequest(),
            ListRootsResult,
            metadata=ServerMessageMetadata(related_request_id=ctx.request_id),
        )
        return result.roots
    except Exception:
        # Client advertised roots but failed to deliver them — don't surface the
        # failure to the upstream server as an internal error.
        return []


async def _forward_roots(context) -> list[Root]:
    """Roots handler for a REMOTE upstream's client (see :func:`_caller_roots`).

    A remote upstream gets a fresh session per request, whose receive loop starts inside
    that request — so ``get_context()`` really is the caller there. A shared stdio child's
    loop is not, which is why its handlers are swapped for :class:`_StdioRouting`'s at
    connect time and this one never runs for it.
    """
    try:
        ctx = get_context()
    except RuntimeError:
        # No active request context (e.g. the upstream asks during handshake).
        return []
    return await _caller_roots(ctx)


# A request's FastMCP context, reduced to what outlives the request's task: its
# RequestContext plus a weakref to the server. Never a live ``Context`` — its properties
# read ContextVars, which hold someone else's values in the session's receive loop (the
# same reason FastMCP's ``StatefulProxyClient`` stashes this tuple).
_Caller = tuple[FastMCPRequestContext, "weakref.ref[FastMCP]"]

# The caller whose turn the current task is running (set by _SerializeClientRequests), so
# code below the middleware can tell its own turn from somebody else's.
_TURN: ContextVar[_Caller | None] = ContextVar("mcpe_bridge_turn", default=None)

# Where a shared stdio child's log notifications go when no caller may have them: the
# bridge's own log, which the supervisor captures with the server's output.
_UPSTREAM_LOG = logging.getLogger("mcpelevator.bridge.upstream")
_LOG_LEVELS = {
    "debug": logging.DEBUG,
    "info": logging.INFO,
    "notice": logging.INFO,
    "warning": logging.WARNING,
    "error": logging.ERROR,
    "critical": logging.CRITICAL,
    "alert": logging.CRITICAL,
    "emergency": logging.CRITICAL,
}


def _caller_of(ctx: Context | None) -> _Caller | None:
    request_context = ctx.request_context if ctx is not None else None
    return None if request_context is None else (request_context, ctx._fastmcp)


def _current_caller() -> _Caller | None:
    try:
        return _caller_of(get_context())
    except RuntimeError:
        return None


@contextlib.contextmanager
def _acting_as(caller: _Caller) -> Iterator[Context | None]:
    """Run a handler as ``caller``'s request: point the request/context/server
    ContextVars at it for the duration, then put back whatever the (long-lived) receive
    loop had. Yields the caller's ``Context``, or None once its server is gone."""
    request_context, server_ref = caller
    server = server_ref()
    if server is None:
        yield None
        return
    ctx = Context(server)
    tokens = (
        fastmcp_request_ctx.set(request_context),
        _current_context.set(ctx),
        _current_server.set(server_ref),
    )
    try:
        yield ctx
    finally:
        _current_server.reset(tokens[2])
        _current_context.reset(tokens[1])
        fastmcp_request_ctx.reset(tokens[0])


def _progress_to(caller: _Caller | None):
    """A progress handler for ONE upstream call, bound to the caller that made it.

    Progress needs no slot: the upstream echoes the progress token its request carried,
    and the session hands each token's notifications to that request's own handler — so
    binding the handler to the caller when the call is made ties progress to exactly the
    right request, concurrent calls included. Without a caller there is nowhere to send it.
    """

    async def report(progress: float, total: float | None, message: str | None) -> None:
        if caller is None:
            return
        with _acting_as(caller) as ctx:
            # A modern caller's leg may already have ended (see _Turn): drop it then.
            if ctx is not None:
                with contextlib.suppress(Exception):
                    await ctx.report_progress(progress, total, message)

    return report


def _log_text(params) -> tuple[str, object]:
    data = params.data
    if isinstance(data, dict) and "msg" in data:  # FastMCP's own log shape
        return str(data["msg"]), data.get("extra")
    return (data if isinstance(data, str) else json.dumps(data)), None


async def _log_to(caller: _Caller | None, params) -> None:
    """Send an upstream log notification to ``caller``, or, when there's no caller or
    its request is gone, to the bridge's own log, so a line is never just dropped."""
    message, extra = _log_text(params)
    if caller is not None:
        with _acting_as(caller) as ctx:
            if ctx is not None:
                try:
                    await ctx.log(
                        message, level=params.level, logger_name=params.logger, extra=extra
                    )
                    return
                except Exception:
                    pass
    prefix = f"[{params.logger}] " if params.logger else ""
    _UPSTREAM_LOG.log(_LOG_LEVELS.get(params.level, logging.INFO), "%s%s", prefix, message)


class _StdioRouting:
    """Decides where a shared stdio child's server-initiated messages go (issue #143).

    The child's one ``ClientSession`` receive loop is started inside whichever request
    first connected it, and its callbacks come from that request's client copy — so
    FastMCP's forwarding handlers (and ``get_context()`` in general) resolve to the FIRST
    caller, not the current one, and a ``roots/list``/sampling/elicitation request could
    land on another client, or on a request that already finished. A request from the
    server names no caller, so the connection alone can't say who it's for.

    These handlers replace the per-copy ones on the shared session (see
    :meth:`_SharedStdioTransport.connect`) and read ``caller`` — ONE slot, owned by the
    transport and so shared by every ``client.new()`` copy — never ``get_context()``:

    * **Default** (``serialize`` off): the slot is never filled, so nothing reaches a
      client. ``roots/list`` answers ``[]`` and log notifications go to the bridge's own
      log. Sampling and elicitation aren't even ADVERTISED to the child — a callback that
      can only refuse would tell a well-behaved server to try them and fail, instead of
      taking its no-capability fallback — so the SDK's own handlers decline any that come.
    * **serialize_client_requests**: :class:`_SerializeClientRequests` runs one proxied
      request at a time and fills the slot for its duration, so a request from the child
      can only be for that caller. It's forwarded when the caller declares the capability;
      with the slot empty (the child asked between calls) it's refused, as it is while a
      call its caller abandoned is still running upstream (``abandoned``, see
      :meth:`_HandshakeOnceProxyClient._await_with_session_monitoring`).

      A caller on the sessionless 2026-07-28 protocol has no back-channel to push on, so
      its ``tools/call`` runs as a :class:`_Turn` instead (``turn``): what the child asks
      is handed back to the caller as an ``InputRequiredResult``, and its answers on the
      retry go to the child's waiting request.

    Progress is the exception: it's tied to its request by token (see :func:`_progress_to`).
    """

    def __init__(self, serialize: bool) -> None:
        self.serialize = serialize
        self.lock = asyncio.Lock()
        self.caller: _Caller | None = None
        # The modern-era turn filling the slot, if the caller is on 2026-07-28 (``_Turn``),
        # and the turns waiting on their caller's retry, by the request_state they handed out.
        self.turn: _Turn | None = None
        self.parked: dict[str, _Turn] = {}
        # Upstream calls whose caller gave up while the child was still working on them.
        # The child may still ask something for one, and nothing says which, so while any
        # is outstanding no server request is forwarded at all.
        self.abandoned: set[asyncio.Future] = set()
        # The child's stderr, teed so a failed call can carry its own lines back
        # (``attach_stderr_on_error``, see _StderrTee); None when that's off.
        self.stderr: _StderrTee | None = None
        self._forward_sampling = create_sampling_callback(default_proxy_sampling_handler)
        self._forward_elicitation = create_elicitation_callback(
            default_proxy_elicitation_handler
        )

    def session_callbacks(self) -> dict:
        # None restores the SDK's default callback, which declines AND leaves the
        # capability out of the handshake (ClientSession advertises exactly the callbacks
        # that aren't its defaults).
        forwards = self.serialize
        return {
            "list_roots_callback": self._list_roots,
            "sampling_callback": self._sampling if forwards else None,
            "elicitation_callback": self._elicitation if forwards else None,
            "logging_callback": self._log,
        }

    def abandon(self, call: asyncio.Future) -> None:
        self.abandoned.add(call)
        call.add_done_callback(self.abandoned.discard)
        _UPSTREAM_LOG.warning(
            "a cancelled call is still running upstream; server-initiated requests are "
            "refused until it finishes"
        )

    def _current(self) -> _Caller | None:
        """The caller a server request may be forwarded to, if any."""
        return None if self.abandoned else self.caller

    def _refusal(self, what: str) -> ErrorData:
        return ErrorData(
            code=INVALID_REQUEST,
            message=(
                f"server-initiated {what} is only forwarded while a client request is in "
                "progress (serialize_client_requests); none is"
            ),
        )

    async def _list_roots(self, context) -> ListRootsResult:
        caller, turn = self._current(), self.turn
        if caller is None:
            return ListRootsResult(roots=[])
        if turn is not None:
            return await turn.roots()
        with _acting_as(caller) as ctx:
            return ListRootsResult(roots=[] if ctx is None else await _caller_roots(ctx))

    async def _forward(self, what: str, capability: ClientCapabilities, forward, context, request):
        caller, turn = self._current(), self.turn
        if caller is None:
            return self._refusal(what)
        if turn is not None:
            return await turn.ask(request)
        with _acting_as(caller) as ctx:
            if ctx is None or not ctx.session.check_client_capability(capability):
                return ErrorData(
                    code=INVALID_REQUEST, message=f"the calling client does not support {what}"
                )
            return await forward(context, request.params)

    async def _sampling(self, context, params):
        capability = ClientCapabilities(sampling=SamplingCapability())
        return await self._forward(
            "sampling", capability, self._forward_sampling, context, CreateMessageRequest(params=params)
        )

    async def _elicitation(self, context, params):
        capability = ClientCapabilities(elicitation=ElicitationCapability())
        return await self._forward(
            "elicitation",
            capability,
            self._forward_elicitation,
            context,
            ElicitRequest(params=params),
        )

    async def _log(self, params) -> None:
        turn = self.turn
        if turn is not None and self._current() is not None:
            return await turn.log(params)
        await _log_to(self._current(), params)


# How long a parked turn waits for its caller's retry. FastMCP seals each request_state
# with an ephemeral key whose tokens expire after this long anyway.
_PARKED_TURN_TTL_S = 600.0

# How many turns one proxy (or group) keeps parked at once. A parked turn outlives the
# connection that parked it, so nothing else bounds them; past this, the upstream's
# request is refused and the call carries on without the input.
_MAX_PARKED_TURNS = 256

# How many of the upstream's requests one turn holds at once. The SDK runs each inbound
# request as its own task, so an upstream can send many before any is answered; past
# this, a request is refused at once.
_MAX_PENDING_PER_TURN = 16

# Per kind of input request: the capability a caller must declare to be asked it, the
# name used in a refusal, and the answers the client may send back.
_INPUT_KINDS = {
    "roots/list": (ClientCapabilities(roots=RootsCapability()), "roots", (ListRootsResult,)),
    "sampling/createMessage": (
        ClientCapabilities(sampling=SamplingCapability()),
        "sampling",
        (CreateMessageResult, CreateMessageResultWithTools),
    ),
    "elicitation/create": (
        ClientCapabilities(elicitation=ElicitationCapability()),
        "elicitation",
        (ElicitResult,),
    ),
}

# The requests that can be answered with an InputRequiredResult, with the FastMCP result
# that carries one through the middleware chain and the error for a retry gone stale.
_INTERACTIVE = {
    "tools/call": (InputRequiredToolResult, ToolError),
    "resources/read": (InputRequiredResourceResult, ResourceError),
    "prompts/get": (InputRequiredPromptResult, PromptError),
}


def _is_modern(ctx: Context | None) -> bool:
    """Is ``ctx``'s caller on the sessionless protocol, with no back-channel to push on?"""
    request_context = ctx.request_context if ctx is not None else None
    return (
        request_context is not None
        and request_context.protocol_version in MODERN_PROTOCOL_VERSIONS
    )


def _abandoned_refusal() -> ErrorData:
    return ErrorData(
        code=INVALID_REQUEST, message="the client abandoned the request this one is for"
    )


class _Turn:
    """A request from a caller on the sessionless 2026-07-28 protocol, across the round
    trips it takes, so the upstream's server-initiated requests still reach that caller.

    The upstream pushes its requests (roots, sampling, elicitation), and a modern caller
    can only be asked by RETURNING them. So the proxied request runs as its own task
    (``run``), and each leg the caller makes waits for whichever comes first: the result,
    or a request from the upstream (:meth:`ask`). A request ends the leg with an
    ``InputRequiredResult`` carrying it, and the turn parks in ``parked`` under a fresh
    ``request_state``, which FastMCP seals and binds to this caller, method, target and
    arguments. The retry hands each answer to the upstream request waiting on it
    (:meth:`resume`) and waits again. Logs and progress go to the leg that's live, and to
    the bridge's log while the turn waits for a retry.

    Which upstream request is whose: for a serialized stdio child (``routing``) the turn
    fills the routing's caller slot and owns its lock until the call is done; for a remote
    upstream or a group member, every request has its own upstream session, whose
    callbacks find the turn through ``_CURRENT_TURN`` (see :class:`_TurnAwareProxyClient`).

    A caller that cancels a leg, or never retries (``_PARKED_TURN_TTL_S``), ends the turn
    (:meth:`end`): the upstream's open and later requests are refused. A per-request
    upstream session is then cancelled, as a cancelled handshake-era request is; a stdio
    child keeps its lock for the call's answer up to ``_CANCELLED_CALL_DRAIN_S`` before
    the call is marked abandoned, the same as a cancelled handshake-era call there.

    A parked turn has no HTTP request open, so the idle sweep would count its upstream
    as idle and could stop it under the waiting request. A group passes ``hold``, which
    keeps the members the turn reached in flight until it resumes or ends. A bridge
    can't do that from here: the supervisor only sees the ``/s`` requests, so a server
    whose idle timeout is shorter than its caller takes to answer can still stop under
    a parked turn (the retry is told to send the request again).
    """

    def __init__(
        self,
        parked: dict[str, _Turn],
        caller: _Caller | None,
        run,
        routing: _StdioRouting | None = None,
        hold=None,
    ) -> None:
        self.parked = parked
        # groups: hold(members) keeps those members awake while the turn is parked and
        # returns the call that lets them go (see GroupHub._hold)
        self._hold = hold
        self._held = None
        self.caller = caller  # the live leg's caller
        self.routing = routing
        self.pending: dict[str, tuple] = {}  # key -> (input request, future for its answer)
        self.sent: set[str] = set()  # keys handed to the caller, awaiting its retry
        self.asked = asyncio.Event()
        self.closed = False
        self.state: str | None = None  # set while parked, waiting on the caller's retry
        self.members: set[str] = set()  # the group members this request reached (groups only)
        self._expiry: asyncio.TimerHandle | None = None
        self._released = False
        self._keys = itertools.count()
        if routing is not None:
            routing.caller, routing.turn = caller, self
        token = _CURRENT_TURN.set(self)
        try:
            self.run = asyncio.ensure_future(run())
        finally:
            _CURRENT_TURN.reset(token)
        self.run.add_done_callback(self._finished)

    async def ask(self, request):
        """Called for a request from the upstream: wait for the caller's answer to it."""
        capability, what, _ = _INPUT_KINDS[request.method]
        if self.closed:
            return _abandoned_refusal()
        capable = False
        if self.caller is not None:
            with _acting_as(self.caller) as ctx:
                capable = ctx is not None and ctx.session.check_client_capability(capability)
        if not capable:
            return ErrorData(
                code=INVALID_REQUEST, message=f"the calling client does not support {what}"
            )
        if len(self.pending) >= _MAX_PENDING_PER_TURN:
            return ErrorData(
                code=INVALID_REQUEST, message="too many requests are waiting on this client"
            )
        key = f"{request.method}#{next(self._keys)}"
        future = asyncio.get_running_loop().create_future()
        self.pending[key] = (request, future)
        self.asked.set()
        try:
            return await future
        finally:
            self.pending.pop(key, None)

    async def roots(self) -> ListRootsResult:
        # Same contract as _caller_roots: anything but real roots reads as none.
        answer = await self.ask(ListRootsRequest())
        return answer if isinstance(answer, ListRootsResult) else ListRootsResult(roots=[])

    async def log(self, params) -> None:
        await _log_to(None if self.state is not None else self.caller, params)

    async def progress(self, progress: float, total: float | None, message: str | None) -> None:
        if self.state is None and self.caller is not None:  # no leg to report on while parked
            await _progress_to(self.caller)(progress, total, message)

    async def leg(self, wrap):
        """Serve one leg: the result, or an ``InputRequiredResult`` (wrapped for the
        middleware chain by ``wrap``) asking for input."""
        while True:
            asked = asyncio.ensure_future(self.asked.wait())
            try:
                await asyncio.wait({self.run, asked}, return_when=asyncio.FIRST_COMPLETED)
            except asyncio.CancelledError:
                self.end()
                raise
            finally:
                asked.cancel()
            if self.run.done():
                return self.run.result()
            self.asked.clear()
            requests = {
                k: request for k, (request, _) in self.pending.items() if k not in self.sent
            }
            if not requests:
                continue  # the upstream withdrew what woke us: keep waiting
            if getattr(self.parked, "closed", False):
                # its group was torn down while this ran: nothing will look it up to
                # resume it, so it can't wait on the caller (see _ParkedTurns)
                reason = "the group serving this request was rebuilt"
            elif len(self.parked) < _MAX_PARKED_TURNS:
                break
            else:
                _UPSTREAM_LOG.warning(
                    "%d requests are already waiting on their clients; refusing this one's "
                    "server-initiated request",
                    len(self.parked),
                )
                reason = "too many requests are waiting on input"
            for key in requests:
                self.pending[key][1].set_result(ErrorData(code=INVALID_REQUEST, message=reason))
        self.sent.update(requests)
        self.state = secrets.token_urlsafe(16)
        self.parked[self.state] = self
        self._expiry = asyncio.get_running_loop().call_later(_PARKED_TURN_TTL_S, self.end)
        if self._hold is not None:
            self._held = self._hold(set(self.members))
        return wrap(InputRequiredResult(input_requests=requests, request_state=self.state))

    def resume(self, caller: _Caller | None, responses) -> None:
        """The caller retried: answer each request it was handed."""
        self._unpark()
        self.caller = caller
        if self.routing is not None and self.routing.turn is self:
            self.routing.caller = caller
        for key in list(self.sent):
            self.sent.discard(key)
            entry = self.pending.get(key)
            if entry is None:
                continue  # the upstream gave up on it
            request, future = entry
            answer = (responses or {}).get(key)
            if not isinstance(answer, _INPUT_KINDS[request.method][2]):
                answer = ErrorData(
                    code=INVALID_REQUEST,
                    message=f"the client sent no valid answer to {request.method}",
                )
            if not future.done():
                future.set_result(answer)

    def end(self) -> None:
        """The caller is gone (a cancelled leg, or no retry in time)."""
        self._unpark()
        if self.closed:
            return
        self.closed = True
        for _, future in self.pending.values():
            if not future.done():
                future.set_result(_abandoned_refusal())
        if self.run.done():
            return
        if self.routing is None:
            self.run.cancel()  # its own upstream session goes with it
            return
        if self.routing.turn is self:
            self.routing.caller = self.routing.turn = None
        _UPSTREAM_LOG.warning(
            "a client abandoned a call that is still running upstream; holding the server "
            "for it a little longer"
        )
        asyncio.get_running_loop().call_later(_CANCELLED_CALL_DRAIN_S, self._drained)

    def _drained(self) -> None:
        if not self.run.done():
            self.routing.abandon(self.run)
            self._release()

    def _unpark(self) -> None:
        if self._expiry is not None:
            self._expiry.cancel()
            self._expiry = None
        if self.state is not None:
            self.parked.pop(self.state, None)
            self.state = None
        if self._held is not None:
            release, self._held = self._held, None
            release()

    def _finished(self, run: asyncio.Future) -> None:
        if not run.cancelled():
            run.exception()  # read here, so an abandoned call's failure isn't logged as lost
        self._release()

    def _release(self) -> None:
        if self._released or self.routing is None:
            return
        self._released = True
        if self.routing.turn is self:
            self.routing.caller = self.routing.turn = None
        self.routing.lock.release()


# The turn whose proxied request the current task is running (set for ``_Turn.run``).
_CURRENT_TURN: ContextVar[_Turn | None] = ContextVar("mcpe_bridge_modern_turn", default=None)


async def _turn_leg(
    ctx: Context, method: str, run, parked: dict, routing=None, members=None, hold=None
):
    """One leg of a modern caller's interactive request: start its turn, or resume the
    parked one its ``request_state`` names (unsealed by FastMCP, so we minted it).

    ``members`` (groups only) returns the server ids mounted now: a turn resumes only
    while every member it reached is still one of them. ``hold`` (groups only) keeps
    the members a parked turn reached from idling out (see :class:`_Turn`)."""
    wrap, error = _INTERACTIVE[method]
    if ctx.request_state is not None:
        turn = parked.get(ctx.request_state)
        if turn is not None and members is not None and not turn.members <= members():
            turn.end()  # a member it reached left, or is now excluded, since it parked
            turn = None
        if turn is None:
            raise error("the request these answers are for has ended; send it again")
        turn.resume(_caller_of(ctx), ctx.input_responses)
    else:
        if routing is not None:
            await routing.lock.acquire()
        try:
            turn = _Turn(parked, _caller_of(ctx), run, routing, hold)
        except BaseException:
            if routing is not None:
                routing.lock.release()
            raise
    return await turn.leg(wrap)


class _ModernTurns(Middleware):
    """Runs each modern caller's interactive request as a :class:`_Turn`, for a proxy whose
    upstream sessions are per request (a remote upstream, or a group's members)."""

    def __init__(self, parked: dict | None = None, members=None, hold=None) -> None:
        self.parked: dict[str, _Turn] = {} if parked is None else parked
        self.members = members  # groups: the server ids mounted now (see _turn_leg)
        self.hold = hold  # groups: keeps a parked turn's members awake (see _turn_leg)

    async def on_request(self, context, call_next):
        ctx = context.fastmcp_context
        if context.method in _INTERACTIVE and _is_modern(ctx):
            return await _turn_leg(
                ctx,
                context.method,
                lambda: call_next(context),
                self.parked,
                members=self.members,
                hold=self.hold,
            )
        return await call_next(context)


# --- a failed call's upstream stderr (attach_stderr_on_error, issue #227) -------------

# The marker that heads the block appended to a failed call's result.
STDERR_MARKER = "[mcpelevator] upstream stderr during this call:"
# How many of the child's latest stderr bytes the ring keeps, and how much of one line
# a window returns.
_STDERR_RING_BYTES = 256 * 1024
_STDERR_LINE_MAX = 4096
# What the appended block carries at most: the window's last lines, then a byte cap.
_STDERR_ATTACH_LINES = 20
_STDERR_ATTACH_BYTES = 2048
# On the error path only: a short settle for lines the child (or a relaying `docker run`)
# writes just after its response, then a bounded wait for the pump to catch up.
_STDERR_SETTLE_S = 0.02
_STDERR_GRACE_S = 0.1


def _pipe_pending(fd: int) -> int:
    """Bytes written into the pipe ``fd`` reads that nobody has read yet (0 where the
    platform can't say, which only loosens where a window starts, see _StderrTee.mark)."""
    try:
        import fcntl
        import termios

        return struct.unpack("i", fcntl.ioctl(fd, termios.FIONREAD, b"\0\0\0\0"))[0]
    except (ImportError, OSError):
        return 0


class _StderrTee:
    """The stdio child's stderr, teed: every byte still goes to the bridge's own stderr
    (so the server's log is unchanged), and the latest bytes are also kept in a ring, so
    a call that fails can carry what was written during it (``attach_stderr_on_error``).

    The child writes into a pipe the bridge owns (``writer`` becomes its stderr, kept
    across respawns), and a daemon thread pumps it. The ring is the raw byte STREAM,
    addressed by position: a call's window is ``[mark() when it takes the child, mark()
    when it fails)``, and ``mark()`` is everything pumped so far plus what still waits in
    the pipe, read under the lock the pump reads under. So bytes the child wrote before a
    call began belong to the call before it even when the pump only gets to them later,
    and a call queued behind another never sees that one's output.

    The server's secret values (``secrets``) are hidden over the raw bytes of the window
    (looking a secret's length past each edge) BEFORE it is split into lines or cut, so a
    secret spanning lines (a PEM key), chunks, or any cap is replaced whole, and one cut
    off by a window or ring edge has its visible part hidden too.
    """

    def __init__(self) -> None:
        self._fd, write_fd = os.pipe()
        # A real file: the child's stderr is duplicated from its descriptor at spawn.
        self.writer = os.fdopen(write_fd, "w")
        self._lock = threading.Lock()
        self._read = 0  # bytes pumped so far, i.e. the offset of the next byte
        self._buf = bytearray()  # the latest bytes, the first at offset ``_base``
        self._base = 0
        self._thread: threading.Thread | None = None
        # The server's secret env values, hidden from every window.
        self.secrets: list[str] = []

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(
                target=self._pump, name="mcpe-upstream-stderr", daemon=True
            )
            self._thread.start()

    def mark(self) -> int:
        """The stream position right now: where a window starts or ends."""
        with self._lock:
            return self._read + _pipe_pending(self._fd)

    async def settled_mark(self) -> int:
        """Where a failed call's window ends: after a short settle for lines written
        just behind the response, wait (boundedly) for the pump to file everything
        written up to there."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + _STDERR_GRACE_S
        await asyncio.sleep(_STDERR_SETTLE_S)
        end = self.mark()
        while loop.time() < deadline:
            with self._lock:
                if self._read >= end:
                    break
            await asyncio.sleep(0.005)
        return end

    def window(self, start: int, end: int) -> list[str]:
        """The non-blank lines written in ``[start, end)``, secrets hidden, each line cut
        to ``_STDERR_LINE_MAX`` characters only after that."""
        look = max((len(v.encode()) for v in self.secrets), default=0)
        with self._lock:
            lo, hi = max(start, self._base), min(end, self._read)
            if hi <= lo:
                return []
            ext_lo, ext_hi = max(self._base, lo - look), min(self._read, hi + look)
            raw = bytes(self._buf[ext_lo - self._base : ext_hi - self._base])
            head_lost = self._base > 0 and ext_lo == self._base
        from app import sealed

        text = sealed.hide_values(
            raw,
            self.secrets,
            lo - ext_lo,
            hi - ext_lo,
            # The stream (so far) ends in the window: a secret may be only half written.
            open_end=hi == ext_hi,
            # The ring dropped what came before: a secret may be only half kept.
            open_start=head_lost,
        )
        lines = (line.rstrip("\r")[:_STDERR_LINE_MAX] for line in text.split("\n"))
        return [line for line in lines if line.strip()]

    def _pump(self) -> None:
        while True:
            try:
                select.select([self._fd], [], [])
                with self._lock:
                    chunk = os.read(self._fd, 65536)
                    self._file(chunk)
            except (OSError, ValueError):
                return
            if not chunk:
                return
            _echo_stderr(chunk)

    def _file(self, chunk: bytes) -> None:
        self._read += len(chunk)
        self._buf += chunk
        if len(self._buf) > _STDERR_RING_BYTES:
            drop = len(self._buf) - _STDERR_RING_BYTES
            del self._buf[:drop]
            self._base += drop


def _echo_stderr(chunk: bytes) -> None:
    """Pass the child's bytes on to the bridge's stderr, as they went before the tee."""
    out = sys.stderr
    try:
        buffer = getattr(out, "buffer", None)
        if buffer is not None:
            out.flush()
            buffer.write(chunk)
            buffer.flush()
        else:
            out.write(chunk.decode("utf-8", "replace"))
            out.flush()
    except Exception:
        pass  # a broken stderr must not stop the pump: the child would block on a full pipe


def _stderr_block(lines: list[str], secrets: list[str] | tuple[str, ...] = ()) -> TextContent:
    """The block appended to a failed call: the window's last lines, each cleaned BEFORE
    the cap, so a cut can't expose half a token — the server's own secret env values
    (``secrets``, longest first) become ``<hidden>``, since a child may echo one bare,
    then app.debug.scrub hides labelled credentials."""
    from app import sealed
    from app.debug import scrub

    kept: list[str] = []
    room = _STDERR_ATTACH_BYTES
    for line in reversed(lines[-_STDERR_ATTACH_LINES:]):
        for value in secrets:
            line = line.replace(value, sealed.HIDDEN)
        line = scrub(line)
        size = len(line.encode()) + 1
        if size > room:
            if not kept:  # one huge line: keep its end, where the error usually is
                kept.append("…" + line.encode()[-(room - 4) :].decode("utf-8", "ignore"))
            break
        kept.append(line)
        room -= size
    return TextContent(type="text", text="\n".join([STDERR_MARKER, *reversed(kept)]))


async def _with_stderr(routing: _StdioRouting, method: str, call):
    """Run ``call`` (one request holding the child), and if it's a ``tools/call`` that
    fails, append the child's stderr from its window to the result.

    An ``isError`` result gets one more ``TextContent`` block. A raised ``ToolError`` (the
    upstream answered with a JSON-RPC error, timed out, or the connection broke) becomes
    the ``isError`` result FastMCP would have sent for it (its message as the first
    block) plus the stderr block, so both failures read the same on every surface: MCP,
    REST's ``is_error`` envelope, a group. Nothing is attached to a success, to an empty
    window, or while a call its caller abandoned still runs on the child (its lines
    can't be told apart from this one's). The window is everything the child wrote while
    this call held it, which is all the bridge can attribute: a child that writes in the
    background (late output from work an earlier call started) can put that in it too,
    as the README states.
    """
    tee = routing.stderr
    if tee is None or method != "tools/call" or routing.abandoned:
        return await call()
    start = tee.mark()
    try:
        result = await call()
    except ToolError as exc:
        lines = tee.window(start, await tee.settled_mark())
        if not lines:
            raise
        return ToolResult(
            content=[TextContent(type="text", text=str(exc)), _stderr_block(lines, tee.secrets)],
            is_error=True,
        )
    if (
        isinstance(result, ToolResult)
        and result.is_error
        and not isinstance(result, InputRequiredToolResult)
    ):
        lines = tee.window(start, await tee.settled_mark())
        if lines:
            return ToolResult(
                content=[*result.content, _stderr_block(lines, tee.secrets)],
                structured_content=result.structured_content,
                meta=result.meta,
                is_error=True,
            )
    return result


class _SerializeClientRequests(Middleware):
    """``serialize_client_requests``: one proxied request at a time per stdio child, with
    the caller slot naming it (see :class:`_StdioRouting`).

    Every MCP request that reaches the child holds the lock for its whole lifetime — the
    REST surface's too, since its in-memory clients request through this same proxy.
    ``initialize`` is the exception: after the child's first handshake it never reaches
    the child (it's answered from the cache, see :class:`_HandshakeOnceProxyClient`), and
    queueing it behind someone's long tool call would stall every new client's connect
    past its init timeout. A request cancelled while queued never takes the lock;
    ``async with`` and the ``finally`` give it back and empty the slot on every exit.

    An interactive request (``tools/call``, ``resources/read``, ``prompts/get``) from a
    caller on the 2026-07-28 protocol runs as a :class:`_Turn` instead, which owns the lock
    until the upstream request is done, across every round trip.

    Holding the child for the whole request is also what makes its stderr attributable:
    with ``attach_stderr_on_error`` a failed ``tools/call`` carries the lines written
    while it held the lock (:func:`_with_stderr`), on either path.
    """

    def __init__(self, routing: _StdioRouting) -> None:
        self.routing = routing

    async def on_request(self, context, call_next):
        if context.method == "initialize":
            return await call_next(context)
        ctx = context.fastmcp_context

        def run():
            return _with_stderr(self.routing, context.method, lambda: call_next(context))

        if context.method in _INTERACTIVE and _is_modern(ctx):
            # The turn's task starts once the lock is taken, so its window does too.
            return await _turn_leg(ctx, context.method, run, self.routing.parked, self.routing)
        caller = _caller_of(ctx)
        async with self.routing.lock:
            self.routing.caller = caller
            turn = _TURN.set(caller)
            try:
                return await run()
            finally:
                _TURN.reset(turn)
                self.routing.caller = None


class _SharedStdioTransport(StdioTransport):
    """A ``StdioTransport`` whose session routes what the child sends back through
    :class:`_StdioRouting`.

    The kept-alive child is one connection shared by every per-request client, and its
    session's callbacks are whatever the FIRST connecting copy passed, so they're
    replaced here with the routing's — the one set every copy shares. (Concurrent first
    connects on a cold child are safe without help: FastMCP 4's ``connect`` serializes
    on its own ``_connect_lock`` and later callers attach to the session it produced.)
    """

    def __init__(
        self,
        *args,
        serialize_client_requests: bool = False,
        attach_stderr_on_error: bool = False,
        secret_values: list[str] | None = None,
        **kwargs,
    ) -> None:
        # Only a serialized child's stderr can be attributed to a call; otherwise the
        # child keeps writing straight to the bridge's stderr, as it always has.
        stderr = _StderrTee() if serialize_client_requests and attach_stderr_on_error else None
        if stderr is not None:
            stderr.secrets = list(secret_values or [])
            kwargs["log_file"] = stderr.writer
        super().__init__(*args, **kwargs)
        self.routing = _StdioRouting(serialize_client_requests)
        self.routing.stderr = stderr

    async def connect(self, **session_kwargs):
        if self.routing.stderr is not None:
            self.routing.stderr.start()
        return await super().connect(**{**session_kwargs, **self.routing.session_callbacks()})


# How long a serialized child stays reserved for a call its caller cancelled (see
# _HandshakeOnceProxyClient._await_with_session_monitoring).
_CANCELLED_CALL_DRAIN_S = 10.0

# One lock per upstream ``ClientSession``, keeping concurrent first requests from racing
# two ``initialize`` calls on it.
_HANDSHAKES: weakref.WeakKeyDictionary[ClientSession, asyncio.Lock] = weakref.WeakKeyDictionary()


class _TurnAwareProxyClient(ProxyClient):
    """A ``ProxyClient`` whose upstream session hands server-initiated requests (and logs)
    to the :class:`_Turn` of the modern caller it's serving, when there is one.

    FastMCP's forwarding callbacks push to the caller's session, which a caller on the
    2026-07-28 protocol doesn't have. Each request gets its own copy of this client (and,
    over HTTP/SSE, its own upstream session) inside its turn's task, so the copy's callbacks
    see that turn in ``_CURRENT_TURN``; with no turn they forward exactly as FastMCP does.
    A stdio child's shared session ignores these: its routing installs its own callbacks.
    """

    # The group member this client reaches, if it's a group's (set by the hub), so a turn
    # knows which members it depends on (see _Turn.members).
    member: str | None = None

    def new(self):
        client = super().new()
        kwargs = client._session_kwargs
        for key, wrap in _TURN_CALLBACKS.items():
            if kwargs.get(key) is not None:
                kwargs[key] = wrap(kwargs[key])
        turn = _CURRENT_TURN.get()  # new() runs in the request's own task, so its turn's
        if turn is not None and self.member is not None:
            turn.members.add(self.member)
        return client

    async def call_tool_mcp(self, name, arguments, progress_handler=None, timeout=None, meta=None):
        # FastMCP's progress handler reports through get_context(), which inside a turn's
        # task is still the FIRST leg; send it to whichever leg is live instead.
        turn = _CURRENT_TURN.get()
        if progress_handler is None and turn is not None:
            progress_handler = turn.progress
        return await super().call_tool_mcp(
            name, arguments, progress_handler=progress_handler, timeout=timeout, meta=meta
        )


def _turn_roots(forward):
    async def callback(context):
        turn = _CURRENT_TURN.get()
        return await (forward(context) if turn is None else turn.roots())

    return callback


def _turn_request(build):
    def wrap(forward):
        async def callback(context, params):
            turn = _CURRENT_TURN.get()
            return await (forward(context, params) if turn is None else turn.ask(build(params)))

        return callback

    return wrap


def _turn_log(forward):
    async def callback(params):
        turn = _CURRENT_TURN.get()
        return await (forward(params) if turn is None else turn.log(params))

    return callback


_TURN_CALLBACKS = {
    "list_roots_callback": _turn_roots,
    "sampling_callback": _turn_request(lambda params: CreateMessageRequest(params=params)),
    "elicitation_callback": _turn_request(lambda params: ElicitRequest(params=params)),
    "logging_callback": _turn_log,
}


class _HandshakeOnceProxyClient(_TurnAwareProxyClient):
    """A ``ProxyClient`` that runs the MCP handshake once per upstream session.

    The proxy serves each request from a fresh ``client.new()`` copy, and every copy
    auto-initializes on connect. Over HTTP/SSE each connect opens a new upstream
    session, so that is one ``initialize`` per session as the spec requires. But
    ``StdioTransport`` keeps its child alive (``keep_alive`` defaults on), so every copy
    attaches to the SAME ``ClientSession`` and re-sends ``initialize`` on the same
    connection. The Python/TS SDKs tolerate that; strict servers — the official Go SDK
    (e.g. github-mcp-server) — reject it with ``duplicate "initialize" received``, and
    every list/call after the first fails (the proxy logs it as "Error during
    list_tools from provider ProxyProvider()" and serves an empty tool list).

    FastMCP 4's connect-time ``_negotiate`` already skips a session that has negotiated
    (and adopts its cached ``InitializeResult``), so what's left is the race: concurrent
    first requests on a cold session would each see it un-negotiated and both send
    ``initialize``. A lock per live session (keyed weakly, so a respawned child
    handshakes afresh) makes the later ones wait and then take the skip; a failed
    handshake leaves the session un-negotiated, so the next request retries it. The init
    timeout covers the wait for the lock too, so a request queued behind a hung
    handshake fails within its own deadline instead of after every attempt ahead of it.
    """

    def _advertises(self, primitive: str) -> bool:
        # Some upstreams reject discovery requests for capabilities they did not
        # advertise. Keep the proxy's empty catalog without making such a request.
        capabilities = self.server_capabilities
        return capabilities is None or getattr(capabilities, primitive) is not None

    async def list_tools(self, *args, **kwargs):
        # FastMCP's convenience method returns the pages collected so far on a
        # cursor loop. Never turn that partial upstream catalog into a final page.
        return await complete_tools(self, *args, **kwargs) if self._advertises("tools") else []

    async def list_resources(self, *args, **kwargs):
        return await super().list_resources(*args, **kwargs) if self._advertises("resources") else []

    async def list_resource_templates(self, *args, **kwargs):
        if not self._advertises("resources"):
            return []
        return await super().list_resource_templates(*args, **kwargs)

    async def list_prompts(self, *args, **kwargs):
        return await super().list_prompts(*args, **kwargs) if self._advertises("prompts") else []

    async def _negotiate(self, timeout=None) -> None:
        if self.session.protocol_version is not None:
            return await super()._negotiate(timeout)
        timeout = self._init_timeout if timeout is None else normalize_timeout_to_seconds(timeout)
        lock = _HANDSHAKES.setdefault(self.session, asyncio.Lock())
        try:
            with anyio.fail_after(timeout):
                async with lock:
                    # A successful discover already negotiates the kept-alive stdio
                    # session. Let the SDK adopt it, including advertised extensions.
                    # Trying initialize afterward is a duplicate on strict servers.
                    if (
                        self._routing() is None
                        and self.mode == "auto"
                        and self.session.protocol_version is None
                        and not self.transport.legacy_only
                    ):
                        rc = fastmcp_request_ctx.get()
                        remote = isinstance(self.transport, StreamableHttpTransport)
                        method = rc._srctx.method if rc is not None else None
                        # Preserve handshake-era tool fields for legacy clients
                        # and a push channel for callers that can supply input.
                        legacy_caller = (
                            rc is not None and rc.protocol_version not in MODERN_PROTOCOL_VERSIONS
                        )
                        can_supply_input = rc is not None and method in _INTERACTIVE and any(
                            rc.session.check_client_capability(capability)
                            for capability, _, _ in _INPUT_KINDS.values()
                        )
                        await negotiate_direct(
                            self.session,
                            prefer_handshake=not remote or legacy_caller or can_supply_input,
                            remote_tools=remote and method in ("tools/list", "tools/call"),
                            handshake_first=legacy_caller,
                        )
                    await super()._negotiate(timeout)
        except TimeoutError as e:
            raise RuntimeError("Failed to initialize server session") from e

    def _routing(self) -> _StdioRouting | None:
        transport = self.transport
        return transport.routing if isinstance(transport, _SharedStdioTransport) else None

    async def call_tool_mcp(self, name, arguments, progress_handler=None, timeout=None, meta=None):
        # The inherited progress handler resolves its caller with get_context(), which in a
        # shared stdio session's receive loop is the FIRST caller — bind it to this one. (A
        # modern caller's turn binds it to the live leg instead, in the base class.)
        if progress_handler is None and _CURRENT_TURN.get() is None and self._routing() is not None:
            progress_handler = _progress_to(_current_caller())
        return await super().call_tool_mcp(
            name, arguments, progress_handler=progress_handler, timeout=timeout, meta=meta
        )

    async def _await_with_session_monitoring(self, coro):
        """Keep a serialized child reserved while it finishes a cancelled call — for a while.

        MCP doesn't pass a caller's cancellation on to the upstream, so the child carries on
        with the call — and may still send a request back for it. Releasing the lock at once
        would let the next caller's slot answer that request. Instead the caller's slot is
        emptied (so anything the child asks from here on is refused) and its turn is held
        until the child's answer arrives; then the cancellation proceeds.

        Held for at most ``_CANCELLED_CALL_DRAIN_S``, though: a call the child never answers
        would otherwise queue every later request to this server behind it until a restart.
        Past that, the call is marked abandoned and the turn released — later requests are
        served, but no server request is forwarded to anyone until the call finishes.
        """
        routing = self._routing()
        caller = _TURN.get()
        if routing is None or caller is None or routing.caller is not caller:
            return await super()._await_with_session_monitoring(coro)
        # The upstream request runs as its own task on the SHARED session, so nothing this
        # copy does once its caller is gone (its session runner stopping, say) can end it
        # early; the copy only ever monitors a shielded view of it. A child that dies still
        # ends it: the session fails every pending request when its stream closes.
        call = asyncio.ensure_future(coro)

        async def until_answered():
            return await asyncio.shield(call)

        try:
            return await super()._await_with_session_monitoring(until_answered())
        except asyncio.CancelledError:
            routing.caller = None
            with anyio.CancelScope(shield=True), contextlib.suppress(Exception):
                with anyio.move_on_after(_CANCELLED_CALL_DRAIN_S):
                    await asyncio.shield(call)
            if not call.done():
                routing.abandon(call)
            raise
        except BaseException:
            call.cancel()  # this copy's session failed: nobody will read the answer
            raise


# SSOT for which env keys the docker CLI itself consumes lives in the docker runner (the
# service layer also rejects these as container env vars). ``is_reserved_docker_env`` is the
# NARROW set we inherit from the operator's env into the CLI; ``is_forbidden_container_env`` is
# the broader "a container must not supply this" set (adds Go proxy vars).
from app.config import is_control_plane_env_var as _is_control_plane_env_var  # noqa: E402
from app.runners.repo import FOREIGN_ENV as _CHECKOUT_FOREIGN_ENV  # noqa: E402
from app.runners import cache as _server_cache  # noqa: E402
from app.runners.docker import (  # noqa: E402
    is_forbidden_container_env as _is_forbidden_container_env,
    is_reserved_docker_env as _is_reserved_docker_env,
)


def _child_env(spec: dict) -> dict[str, str]:
    """Environment for a stdio child.

    Default (npx/uvx/command): merge the bridge's inherited environment (PATH, HOME, proxy/CA,
    caches) with the server-specific vars so tools resolve; server vars win. The elevator's OWN
    ``MCPE_*`` config namespace is stripped first, so a passthrough server — even one that shells out
    to docker or reads ``BASH_ENV`` — does not INHERIT the control plane's secrets (admin token,
    signing keys, DB/data dir), and the secret subset is also kept out of the bridge parent's env
    (``ServerUnit._bridge_env``) so it isn't recoverable from ``/proc/<ppid>/environ``. NOTE: on a
    same-UID host without process isolation a child can still read an operator-supplied admin token
    from the control-plane process's own ``/proc/<pid>/environ``; a hard guarantee needs the docker
    runner, a separate UID / PID namespace / ``hidepid``, or supplying the token off-env. This env
    boundary is the primary in-process mitigation; the registry's shell-wrapped-docker detection is
    best-effort defense-in-depth on top of it. See docs/security.md.

    When the spec sets ``minimal_env`` (the docker runner), pass ONLY the bridge's docker-CLI env
    (PATH/HOME + the operator's ``DOCKER_*`` config) plus the server's NON-reserved vars — never the
    full ``os.environ`` — so the elevator's secrets can't leak into a container via a ``-e KEY``
    passthrough.
    """
    server_env = dict(spec.get("env") or {})
    if spec.get("minimal_env"):
        # The CLI's own env from the bridge: PATH/HOME + ALL the operator's DOCKER_* config
        # (DOCKER_HOST to reach dind, DOCKER_API_VERSION, DOCKER_CONFIG, …) so the runner CLI
        # behaves like the control plane's.
        base = {k: v for k, v in os.environ.items() if _is_reserved_docker_env(k)}
        # Strip forbidden keys from the server's env: a server-declared DOCKER_HOST /
        # DOCKER_API_VERSION / PATH must never retarget or alter the docker CLI (breaking dind
        # isolation or the daemon request), and a proxy var (HTTP_PROXY/…) must never land in the
        # CLI's env where it could reroute the control-plane's own daemon request on a TCP
        # DOCKER_HOST. `base` (the bridge's copies) wins. The service layer already rejects these;
        # this is defense in depth for a legacy row.
        safe = {k: v for k, v in server_env.items() if not _is_forbidden_container_env(k)}
        return {**safe, **base}
    # Scrub the control plane's own secrets from the inherited env before a passthrough child sees
    # it; a server may still set an ``MCPE_``-named var explicitly (it wins) — that carries the
    # operator's chosen value, not the elevator's.
    base = {k: v for k, v in os.environ.items() if not _is_control_plane_env_var(k)}
    if spec.get("checkout"):
        # A source checkout runs from its own .venv, never the control plane's.
        for key in _CHECKOUT_FOREIGN_ENV:
            base.pop(key, None)
    # The server's own cache directory (app.runners.cache), handed over by the unit in the
    # bridge's env: XDG_CACHE_HOME / PLAYWRIGHT_BROWSERS_PATH, unless the server sets them.
    cache_dir = os.environ.get(_server_cache.BRIDGE_ENV_KEY)
    cache = _server_cache.cache_env(cache_dir) if cache_dir else {}
    return {**base, **cache, **server_env}


def _build_oauth_auth(oauth: dict):
    """Build a refresh-only OAuth httpx auth for a remote upstream.

    The interactive authorization already happened in the control plane (see
    ``app.auth.oauth_flow``); the tokens + DCR client info live in the shared file
    store. Here the bridge only needs an ``OAuthClientProvider`` that reads those
    tokens and refreshes them automatically as the access token expires. Discovery
    metadata is preloaded from the store so refresh targets the real token endpoint
    rather than the SDK's ``<server-url>/token`` fallback.

    The redirect/callback handlers raise: a bridge can't run an interactive sign-in.
    If the refresh token itself has lapsed, the upstream 401 leads here, the request
    fails, and the server goes unhealthy — the operator re-authenticates from the UI.
    """
    from app.auth.oauth_client import SingleChannelOAuthClientProvider
    from app.auth.oauth_store import ServerTokenStorage  # local import: keeps bridge import light

    from mcp.client.auth import TokenStorage
    from mcp.shared.auth import OAuthClientMetadata
    from pydantic import AnyHttpUrl

    async def _no_interactive(*_args, **_kwargs):
        raise RuntimeError(
            "this upstream needs OAuth sign-in — re-authenticate it from the mcpelevator UI"
        )

    class _RefreshOnlyStorage(TokenStorage):
        """Bridge-side storage: reads tokens/client info and writes back REFRESHED tokens,
        but never persists a client REGISTRATION. Client registration is the control plane's
        interactive job. The primary guard against a probe-time DCR is the no-tokens early
        return in ``_build_oauth_auth`` (an unauthenticated server gets no provider at all);
        this no-op ``set_client_info`` is defense in depth for the residual case where tokens
        exist but a refresh has failed, so the SDK re-enters the 401 path — we still refuse to
        write a bridge-side registration (which would recreate a cleared file for the dummy
        loopback redirect)."""

        def __init__(self, inner: ServerTokenStorage):
            self._inner = inner

        async def get_tokens(self):
            return await self._inner.get_tokens()

        async def set_tokens(self, tokens) -> None:
            await self._inner.set_tokens(tokens)  # a real refresh must persist

        async def get_client_info(self):
            return await self._inner.get_client_info()

        async def set_client_info(self, client_info) -> None:
            return  # no-op: the bridge never registers a client

    url = oauth["url"]
    storage = ServerTokenStorage(oauth["server_id"])
    if not storage.status().get("authenticated"):
        # No stored access token yet (fresh create / post-Disconnect / lapsed refresh). Do
        # NOT attach an OAuth provider at all: with no stored client_info the SDK's 401 path
        # performs Dynamic Client Registration against the UPSTREAM on every readiness probe —
        # creating a throwaway client and burning the provider's registration quota — before
        # ``_no_interactive`` can stop it. (The no-op ``set_client_info`` below only blocks
        # LOCAL persistence of that registration, not the upstream call.) Returning ``None``
        # means the probe just gets a clean 401 with no OAuth requests at all, and the server
        # surfaces as needing sign-in. Re-authenticating from the UI restarts the bridge, which
        # rebuilds this with tokens present and a real refresh-capable provider.
        return None
    client_metadata = OAuthClientMetadata(
        client_name="mcpelevator",
        # Never used for refresh, but the model requires a redirect URI; a loopback
        # placeholder is fine (the bridge never performs an interactive grant).
        redirect_uris=[AnyHttpUrl("http://127.0.0.1/callback")],
        grant_types=["authorization_code", "refresh_token"],
        response_types=["code"],
        scope=oauth.get("scopes") or None,
    )
    # The SHARED provider, not a locally composed one: refresh sends token requests too,
    # so it needs the same one-credential-channel rule the control plane applies to the
    # code exchange — otherwise a sign-in would succeed and then fail at the first
    # refresh against a Basic-registered client.
    provider = SingleChannelOAuthClientProvider(
        server_url=url,
        client_metadata=client_metadata,
        storage=_RefreshOnlyStorage(storage),
        redirect_handler=_no_interactive,
        callback_handler=_no_interactive,
    )
    # Preload the discovered auth-server metadata so refresh knows the token endpoint
    # without a fresh 401/discovery round-trip (see ServerTokenStorage.set_metadata).
    metadata = storage.get_metadata()
    if metadata is not None:
        provider.context.oauth_metadata = metadata
    # Preload the protected-resource metadata too: if the auth server bound the tokens to
    # the PRM ``resource`` (a parent of the MCP URL), refresh must use that same resource,
    # not one recomputed from the URL — otherwise a resource-bound refresh is rejected.
    prm = storage.get_protected_resource_metadata()
    if prm is not None:
        provider.context.protected_resource_metadata = prm
    # Preload the stored token expiry so a lapsed access token is *refreshed* (silent)
    # rather than mistaken for valid and driven into the interactive 401 path.
    expiry = storage.get_token_expiry()
    if expiry is not None:
        provider.context.token_expiry_time = expiry
    # The SDK resets context.token_expiry_time from each refresh response's expires_in via
    # calculate_token_expiry(); when the provider OMITS expires_in that becomes None and
    # is_token_valid() then treats the access token as valid FOREVER — so a token that actually
    # lapses is sent stale and 401s into the (headless-impossible) interactive path until the
    # bridge restarts. Mirror the file store's default-TTL policy in memory (see
    # ServerTokenStorage._expires_at_for) so a running bridge keeps refreshing proactively:
    # when a refresh carries a refresh token but no expires_in, stamp the same modest fallback.
    import time as _time

    from mcp.shared.auth_utils import calculate_token_expiry

    from app.auth.oauth_store import _DEFAULT_REFRESHABLE_TTL

    _context = provider.context

    def _update_token_expiry(token) -> None:
        if token.expires_in is None and token.refresh_token:
            _context.token_expiry_time = _time.time() + _DEFAULT_REFRESHABLE_TTL
        else:
            _context.token_expiry_time = calculate_token_expiry(token.expires_in)

    # Instance-level override: the SDK calls ``self.context.update_token_expiry(token)`` from
    # both token-exchange and refresh handlers, so shadowing it on the instance covers both. If
    # a future SDK inlines the calc this simply stops applying (no breakage).
    _context.update_token_expiry = _update_token_expiry
    return provider


# `_meta` namespace under which a renamed tool carries its upstream name. PUBLIC: it's a
# contract between this bridge and the control plane's discovery probe
# (supervisor.unit.tool_summary), which reads it back so a rename never costs the UI the
# tool's stable identity. Namespaced to keep it clear of the upstream server's own meta
# and FastMCP's.
UPSTREAM_META_KEY = "io.mcpelevator/upstream"

# `normalize_schema_dialect` rewrites a `$schema` declaring exactly draft-07 — the dialect
# the MCP TypeScript SDK hardcodes with no config option (mcpelevator/mcpelevator#123) — to
# this one. 2020-12 is what the MCP spec itself targets and what a strict client's default
# validator expects; rewriting only the dialect pointer (never the schema's actual keywords)
# is safe for the common case a proxied tool schema is in — plain type/properties/required
# with nothing draft-07-specific — PROVIDED the source dialect really is draft-07: an older
# dialect (draft-04's boolean-form `exclusiveMinimum`/`exclusiveMaximum`, for one) has its
# own incompatibilities this module doesn't catalogue, so normalization intentionally covers
# ONLY draft-07's known-safe-when-guarded case (see `_DRAFT_07_SCHEMA_URIS`,
# `_has_incompatible_draft07_construct`) and leaves every other dialect — including one we've
# simply never seen — exactly as declared.
_SCHEMA_DIALECT_2020_12 = "https://json-schema.org/draft/2020-12/schema"

# Every `$schema` string form draft-07 is plausibly declared with (with/without the trailing
# `#` fragment some generators omit; http vs the https json-schema.org now also serves).
_DRAFT_07_SCHEMA_URIS = frozenset(
    {
        "http://json-schema.org/draft-07/schema#",
        "http://json-schema.org/draft-07/schema",
        "https://json-schema.org/draft-07/schema#",
        "https://json-schema.org/draft-07/schema",
    }
)

# Keyword positions whose value is DIRECTLY a sub-schema (not a schema wrapped in another
# structure) — a construct nested under one of these still needs checking.
_SCHEMA_KEYWORDS = (
    "additionalProperties",
    "unevaluatedProperties",
    "unevaluatedItems",
    "items",  # only when NOT list-valued — the list-valued (tuple) case is the construct itself
    "contains",
    "propertyNames",
    "not",
    "if",
    "then",
    "else",
    # `contentSchema` postdates draft-07, so draft-07 doesn't treat its value as a schema at
    # all and never meta-validates it. After the relabel 2020-12 DOES, so a draft-07-only
    # construct hiding in there (a tuple-form `items`, say) would turn the client's
    # "unsupported dialect" complaint into an "invalid schema" one — a different error, not a
    # fix. Walking it means such a schema is skipped instead (#124 review). The keyword itself
    # is annotation-only in 2020-12, so its presence alone asserts nothing and is not listed
    # in `_POST_DRAFT_07_ASSERTION_KEYWORDS`.
    "contentSchema",
    # `additionalItems` is deliberately NOT here (removed on review, #124). It's only
    # meaningful in draft-07 beside a TUPLE-form `items` — a shape the parent-node check above
    # already disqualifies unconditionally, so by the time this table is consulted `items` is
    # always absent or single-schema, where draft-07 itself says implementations SHOULD ignore
    # `additionalItems`. It's also not a recognized 2020-12 applicator keyword at all. Walking
    # it therefore never protects against a REAL behavior change in the only branch that's
    # reachable — it only produces false positives, refusing a schema that's fully portable.
)
# Keyword positions whose value is a LIST of sub-schemas. `prefixItems` is deliberately NOT
# here: it postdates draft-07, so its mere presence is itself an incompatibility (see
# `_POST_DRAFT_07_ASSERTION_KEYWORDS`) and the walk stops at that node rather than descending.
_SCHEMA_LIST_KEYWORDS = ("allOf", "anyOf", "oneOf")
# Keyword positions whose value is a MAP OF ARBITRARY NAME -> sub-schema — the keys are
# property/definition NAMES, never schema keywords, so they must never be checked as if they
# were one (a property literally named "dependencies" is not the `dependencies` keyword).
# `dependencies` is a member because its own values are schemas too (a member may instead be a
# string ARRAY — the property-dependency form — and a non-dict member simply walks to "no
# construct found", so the mixed shape needs no special case). It's walked because 2020-12's
# root meta-schema constrains those members via `$dynamicRef: "#meta"`, so a member that is
# meta-valid under draft-07 but not under 2020-12 would still swap the client's complaint
# rather than fix it — see `_ANNOTATION_ONLY_KEYWORDS` for why the keyword is nonetheless an
# acceptable `$ref` sibling (#124 review).
_SCHEMA_NAME_MAP_KEYWORDS = (
    "properties",
    "patternProperties",
    "$defs",
    "definitions",
    "dependencies",
)

# Pure annotations: keywords that carry no validation behavior in EITHER dialect, so their
# presence beside `$ref` is never the sibling-semantics hazard below — only a keyword that
# changes MEANING across the dialect boundary matters there. `definitions`/`$defs` belong here
# too: they're inert reusable-schema containers, not constraints on the node they sit in — a
# nested incompatibility inside one is still caught separately, via `_SCHEMA_NAME_MAP_KEYWORDS`
# recursing into their values regardless of this set (#124 review).
# `format`, `contentEncoding`, and `contentMediaType` belong here for the SAME judgment call,
# not three different ones: draft-07's own spec permits all three as OPTIONAL, disableable
# validation assertions (verified against the draft-07 meta-schema, not assumed), while
# 2020-12's default vocabulary makes all three annotation-only. Evaluating an annotation as a
# `$ref` sibling has no effect on the validation OUTCOME — identical to draft-07 ignoring it as
# a sibling — so the `$ref`-sibling question doesn't turn on whether draft-07 COULD have
# asserted it, only on what 2020-12 does with it. See the module note below
# `_POST_DRAFT_07_ASSERTION_KEYWORDS` for the fuller version of this argument. `contentSchema`
# is deliberately NOT here: it's schema-VALUED, with its own shape and nested-incompatibility
# handling via `_SCHEMA_KEYWORDS`/`_POST_DRAFT_07_VALUE_SHAPES`, so it earns its own review
# rather than riding on this list (#124 review).
#
# `$id` is deliberately NOT here. It carries no ASSERTION, but it is an identifier that steers
# reference RESOLUTION, and that resolution differs across the boundary — see
# `_has_incompatible_draft07_construct` (#124 review).
#
# The last four entries are here for a DIFFERENT reason than the annotations above: they
# aren't annotations under 2020-12, they carry no EVALUATION behavior there at all, which makes
# them equally inert beside `$ref` either side of the relabel. `additionalItems` is absent from
# every 2020-12 meta-schema — not even in the deprecated-but-retained block — so it's outright
# unrecognized; `$recursiveAnchor`/`$recursiveRef` are listed but deprecated, superseded by
# `$dynamicAnchor`/`$dynamicRef`, so 2020-12 meta-validates their SHAPE without ever acting on
# them. That shape check still applies here: it lives in `_POST_DRAFT_07_VALUE_SHAPES`, which
# runs on every node regardless of `$ref`, so exempting them as siblings can't smuggle a
# malformed value past (#124 review).
#
# `dependencies` joins them on the same footing, and ONLY as a `$ref` sibling. Away from a
# `$ref` it is the flagship under-enforcement case this whole guard exists for (draft-07
# asserts it, 2020-12 does not — see `_has_incompatible_draft07_construct`), so it stays an
# unconditional rejection there. Beside a `$ref` that asymmetry disappears: draft-07 ignores
# EVERY `$ref` sibling, so the constraint was already dead under the declared dialect and the
# relabel drops nothing. Verified against the published meta-schemas rather than assumed —
# 2020-12 lists `dependencies` in its ROOT schema's `properties` only, inside no `$vocabulary`
# member, which is exactly what "shape-checked, never evaluated" looks like (#124 review).
_ANNOTATION_ONLY_KEYWORDS = frozenset(
    {
        "$schema",
        "$comment",
        "title",
        "description",
        "default",
        "examples",
        "deprecated",
        "readOnly",
        "writeOnly",
        "definitions",
        "$defs",
        "format",
        "contentEncoding",
        "contentMediaType",
        "additionalItems",
        "$recursiveAnchor",
        "$recursiveRef",
        "dependencies",
    }
)

# Keywords INTRODUCED AFTER draft-07 (2019-09 and 2020-12) that carry validation behavior. A
# draft-07 validator doesn't recognize them, and an unrecognized keyword is IGNORED — so under
# the declared dialect they assert nothing. Relabeling the schema to 2020-12 switches every one
# of them on, and arguments the upstream tool accepted can start being rejected. That's the
# same over-enforcement hazard as an asserting `$ref` sibling, reached by a different route,
# and it's a CLASS rather than a list of one-offs: `unevaluatedProperties`, then
# `dependentRequired`, then `prefixItems` each arrived as its own review round on #124, so the
# whole class is catalogued here at once. Purely-annotational post-draft-07 additions
# (`deprecated`, `contentSchema`) are NOT here — they assert nothing in either dialect.
_POST_DRAFT_07_ASSERTION_KEYWORDS = frozenset(
    {
        # 2019-09
        "unevaluatedProperties",
        "unevaluatedItems",
        "dependentRequired",
        "dependentSchemas",
        # 2020-12
        "prefixItems",
        "$dynamicRef",
    }
)

# Nesting depth past which the walk gives up and reports "incompatible" instead of recursing
# further. Two Python frames per schema level, so this stays an order of magnitude clear of the
# default interpreter limit while sitting far above any real tool schema (the deepest thing a
# generator plausibly emits is a handful of levels).
_MAX_SCHEMA_DEPTH = 100

# 2020-12's ANCHOR-NAME shape (`meta/core#/$defs/anchorString`), used to tell a value that
# survives the relabel from one that only ever passed because draft-07 wasn't looking.
_ANCHOR_STRING_RE = re.compile(r"[A-Za-z_][-A-Za-z0-9._]*\Z")
# `meta/core`'s own `$id` pattern, verbatim: no fragment, or an empty one.
_ID_PORTABLE_RE = re.compile(r"[^#]*#?\Z")
# A `$ref` at a `$defs`/`definitions` MEMBER and nothing deeper — `[^/]+` stops at the member,
# so `#/$defs/T` matches and `#/$defs/T/default` does not. See `_ref_targets_a_walked_container`
# for why depth matters. (`[^/]+` is also correct for JSON Pointer escaping: a member name
# containing a slash is encoded `~1`, which carries no literal `/`.)
_WALKED_REF_TARGET_RE = re.compile(r"#/(?:\$defs|definitions)/[^/]+\Z")


def _is_anchor_string(value: object) -> bool:
    return isinstance(value, str) and _ANCHOR_STRING_RE.fullmatch(value) is not None


def _is_non_negative_int(value: object) -> bool:
    """2020-12's ``nonNegativeInteger``. JSON Schema's ``integer`` is a MATHEMATICAL property,
    not a syntactic one — "a number with a zero fractional part" — so an upstream that encoded
    a bound as ``0.0`` or ``1e0`` (both `float` after JSON decoding) is meta-valid and must not
    be refused (#124 review). `bool` is excluded despite subclassing `int`; `inf`/`nan` fall out
    of `is_integer()` on their own."""
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return value >= 0
    return isinstance(value, float) and value.is_integer() and value >= 0


def _is_object(value: object) -> bool:
    return isinstance(value, dict)


def _is_bool(value: object) -> bool:
    return isinstance(value, bool)


def _is_schema_value(value: object) -> bool:
    """2020-12 models a schema as ``["object", "boolean"]``."""
    return isinstance(value, dict | bool)


def _is_schema_map(value: object) -> bool:
    """An object whose every member is itself a schema — 2020-12's shape for ``$defs``. The
    MEMBERS matter as much as the container: the walk descends into them looking for
    incompatible constructs, but a non-dict member is simply skipped there (there's nothing to
    inspect), so a scalar would slip past on the outer check alone (#124 review)."""
    return isinstance(value, dict) and all(_is_schema_value(member) for member in value.values())
# NOT here, deliberately: `$recursiveRef`/`$recursiveAnchor` carry no EVALUATION behavior
# after the relabel — 2020-12 superseded them with `$dynamicRef`/`$dynamicAnchor` — so
# blanket-skipping them would leave the strict client refusing a tool this toggle could have
# fixed. But 2020-12's ROOT meta-schema does still list both as deprecated keywords and
# CONSTRAINS THEIR SHAPE (`$recursiveAnchor` → an anchor string, `$recursiveRef` → a
# URI-reference string), so a value that only ever passed because draft-07 treated the name as
# unknown (`$recursiveAnchor: true`) turns the schema meta-invalid once relabeled. They're
# therefore checked BY VALUE in `_has_incompatible_draft07_construct` rather than by presence
# (#124 review). Same for the `contains` bounds, which live there for a second reason too.
#
# Keywords 2020-12 KNOWS and draft-07 does NOT, whose VALUE 2020-12's meta-schema constrains,
# mapped to the predicate that says "this value survives the relabel". draft-07 never inspects
# an unknown keyword's value, so a wrong-shaped one is free today and only becomes a problem
# once the relabel makes the name meaningful — at which point the schema is meta-invalid and
# the strict client refuses it over THAT instead. Shapes taken from the 2020-12 meta-schemas
# directly (`meta/core`, `meta/validation`, `meta/content`, `meta/meta-data`) rather than from
# memory. `definitions` is absent on purpose: draft-07 constrains it to an object too, so a
# malformed one is equally invalid before and after — not a relabel-induced change (#124 review).
_POST_DRAFT_07_VALUE_SHAPES: dict[str, Callable[[object], bool]] = {
    # Deprecated-but-retained in the 2020-12 ROOT meta-schema, which still constrains them.
    "$recursiveAnchor": _is_anchor_string,
    "$recursiveRef": lambda value: isinstance(value, str),
    # 2019-09+ keywords whose shape 2020-12 pins. `definitions` is NOT the equivalent case:
    # draft-07 constrains its members to schemas too, so a malformed one is invalid either
    # side of the relabel.
    "$defs": _is_schema_map,
    "contentSchema": _is_schema_value,
    "deprecated": _is_bool,
    "minContains": _is_non_negative_int,
    "maxContains": _is_non_negative_int,
}

# `format` is ALSO deliberately not guarded, and this one is a judgement call worth stating
# (#124 review). The delta is real: 2020-12's default meta-schema requires the
# `format-annotation` vocabulary, so `format` is annotation-only there, while draft-07 lets an
# implementation assert it — a client that asserted formats under draft-07 and honours
# vocabularies under 2020-12 would stop rejecting a malformed `email`. It is excluded anyway
# because draft-07 never GUARANTEED assertion: its own spec makes format-as-assertion
# optional, opt-outable implementation behavior, so the relabel drops something the declared
# dialect only ever said MAY happen. That is categorically different from `dependencies` (a
# guaranteed constraint that silently vanishes) or `unevaluatedProperties` (a guaranteed
# constraint that silently switches on), which is the line this guard draws: it protects
# semantics the dialect promises, not behaviors an implementation was free to skip. The
# practical stake is the whole feature — `format` appears in a large share of real
# TypeScript-SDK tool schemas, so guarding it would refuse to normalize most of the tools
# issue #123 is about, and the operator would be left with the unsupported-dialect error the
# toggle exists to clear. The toggle's help text names this explicitly so the choice is the
# operator's, not a silent one.


def _id_is_portable(value: object) -> bool:
    """Whether ``$id`` would still satisfy 2020-12, whose ``meta/core`` constrains it with
    ``^[^#]*#?$``: no fragment, or an empty one (kept for backward compatibility). draft-07's
    plain-name anchor form (``"https://example.test/tool#thing"``) is out — that role moved to
    ``$anchor`` — and so is anything with a second ``#``. The meta-schema's own pattern is used
    verbatim rather than approximated, since a hand-rolled version missed ``"a#b#"`` (#124
    review). A non-string ``$id`` is malformed rather than legacy; it reports portable here and
    is left to the same pass-through the malformed-``$schema`` case gets."""
    return not isinstance(value, str) or _ID_PORTABLE_RE.fullmatch(value) is not None


def _has_non_portable_value(schema: dict) -> bool:
    """Whether any keyword 2020-12 knows — and draft-07 does NOT — carries a value that
    2020-12's meta-schema would reject. draft-07 never looks at an unknown keyword's value, so
    such a value costs nothing today and only bites once the relabel makes the name meaningful:
    the schema becomes meta-invalid and the strict client refuses the tool over that instead,
    which is a swapped complaint rather than the fix the toggle promises (#124 review)."""
    return any(
        key in schema and not is_portable(schema[key])
        for key, is_portable in _POST_DRAFT_07_VALUE_SHAPES.items()
    )


def _ref_targets_a_walked_container(value: object) -> bool:
    """Whether a `$ref` fragment points somewhere `_has_incompatible_draft07_construct` is
    GUARANTEED to have inspected regardless of whether anything references it — a `$defs`/
    `definitions` member, which `_SCHEMA_NAME_MAP_KEYWORDS` walks unconditionally.

    The match is the member ITSELF and nothing below it: `#/$defs/T` yes, `#/$defs/T/default`
    no. The walk inspects `T` as a schema, which does NOT mean it inspected every JSON value
    inside `T` — `T`'s own `default` is an annotation the walk has no reason to descend into,
    so a pointer aimed there is aimed somewhere unexamined, exactly like the top-level case
    (#124 review). A prefix test would have waved that through.

    This function does NOT resolve JSON Pointers in general — no cycle handling, no walking
    the document by the referenced path. It only recognizes the ONE idiomatic shape every real
    generator (including the MCP TypeScript SDK) produces. Anything else — a pointer into a
    position this module doesn't independently walk, an external reference, a bare `#` — is
    treated as unverifiable and therefore incompatible: an unreferenced sibling like `default`
    can itself hold a schema that only becomes load-bearing through such a `$ref`, and the
    small cost of leaving those rare shapes under draft-07 buys real safety against a full
    resolver's complexity (recursive-schema cycles, escaping, external documents) for a case
    that essentially never occurs in generated tool schemas (#124 review)."""
    return isinstance(value, str) and _WALKED_REF_TARGET_RE.fullmatch(value) is not None


def _shifts_reference_resolution(schema: dict, *, is_root: bool) -> bool:
    """Whether relabeling could make a reference resolve somewhere else, or leave behind an
    identifier 2020-12 rejects. See the ``$id`` and ``$anchor`` bullets in
    ``_has_incompatible_draft07_construct``."""
    if "$anchor" in schema or "$dynamicAnchor" in schema or "$vocabulary" in schema:
        return True
    if "$id" in schema and (not is_root or "$ref" in schema or not _id_is_portable(schema["$id"])):
        return True
    if "$ref" not in schema:
        return False
    # draft-07 ignores every sibling of `$ref`; 2020-12 evaluates them.
    if any(key not in _ANNOTATION_ONLY_KEYWORDS for key in schema if key != "$ref"):
        return True
    # A sibling can be clean and the rewrite still unsafe: the REFERENCED schema might carry
    # an incompatibility this walk never inspected, because normally nothing but `$ref`
    # resolution makes an arbitrary JSON Pointer target load-bearing as a schema.
    return not _ref_targets_a_walked_container(schema["$ref"])


def _activates_a_dormant_assertion(schema: dict) -> bool:
    """Whether relabeling would switch ON a constraint draft-07 ignored — the whole
    ``_POST_DRAFT_07_ASSERTION_KEYWORDS`` class, plus the ``contains`` bounds, which only bite
    when a sibling ``contains`` gives them something to apply to."""
    if not _POST_DRAFT_07_ASSERTION_KEYWORDS.isdisjoint(schema):
        return True
    return "contains" in schema and ("minContains" in schema or "maxContains" in schema)


def _has_incompatible_child(schema: dict, depth: int) -> bool:
    """Recurse, but ONLY through positions the JSON Schema grammar declares as sub-schemas."""
    for key in _SCHEMA_KEYWORDS:
        if key in schema and _has_incompatible_draft07_construct(
            schema[key], is_root=False, depth=depth
        ):
            return True
    for key in _SCHEMA_LIST_KEYWORDS:
        sub = schema.get(key)
        if isinstance(sub, list) and any(
            _has_incompatible_draft07_construct(v, is_root=False, depth=depth) for v in sub
        ):
            return True
    for key in _SCHEMA_NAME_MAP_KEYWORDS:
        sub = schema.get(key)
        if isinstance(sub, dict) and any(
            _has_incompatible_draft07_construct(v, is_root=False, depth=depth)
            for v in sub.values()
        ):
            return True
    return False


def _has_incompatible_draft07_construct(
    schema: object, *, is_root: bool = True, depth: int = 0
) -> bool:
    """Whether ``schema`` (a JSON Schema node) uses a keyword whose MEANING changed between
    draft-07 and 2020-12 — so relabeling `$schema` alone would silently mis-declare it, not
    just rename it. The cases below (mcpelevator/mcpelevator#123 and #124 review), each
    delegated to a named predicate so the families stay separable:

    * An array-valued ``items`` means positional TUPLE validation in draft-07, but ``items``
      must be a single schema in 2020-12 (tuples moved to ``prefixItems``) — left as
      array-valued under a 2020-12 label, a strict validator either rejects the schema
      outright or silently stops enforcing the per-position types.
    * ``dependencies`` (property/schema dependencies) is evaluated by no 2020-12 vocabulary
      (it split into ``dependentRequired``/``dependentSchemas``, and survives only as a
      deprecated shape in the root meta-schema) — left in place, it would just be ignored,
      silently DROPPING whatever constraint the upstream author intended
      (under-enforcement). The one exception is ``dependencies`` beside a ``$ref``, where
      draft-07 was already ignoring it along with every other sibling: nothing is dropped
      because nothing was being asserted, so that shape stays normalizable (#124 review).
    * ``$ref`` alongside an ASSERTION keyword (``required``, ``minLength``, a sibling
      ``properties``, …): draft-07 ignores every sibling of ``$ref`` and validates only the
      referenced schema; 2020-12 evaluates the siblings too. Relabeling such a schema makes
      it STRICTER — arguments the upstream tool previously accepted (because the sibling was
      silently ignored) can start failing validation post-proxy (over-enforcement, the
      mirror image of the ``dependencies`` case). Pure-annotation siblings
      (``_ANNOTATION_ONLY_KEYWORDS`` — ``title``, ``description``, ``definitions``/``$defs``,
      …) don't count: they carry no validation behavior in either dialect, so their presence
      changes nothing.
    * Any keyword ADDED AFTER draft-07 that asserts something
      (``_POST_DRAFT_07_ASSERTION_KEYWORDS`` — ``unevaluatedProperties``,
      ``dependentRequired``, ``prefixItems``, ``$dynamicRef``, …; ``minContains``/
      ``maxContains`` are deliberately NOT members, see below). draft-07 ignores what it
      doesn't recognize, so under the declared dialect these assert nothing; the relabel
      switches them on, and arguments the upstream tool accepted can start being rejected —
      the same over-enforcement hazard as the ``$ref``-sibling case, reached by a different
      route.
    * ``$id`` in a SUBSCHEMA, or beside a ``$ref``. ``$id`` asserts nothing, but it steers
      reference RESOLUTION, and resolution is exactly what moved across this boundary. Beside
      a ``$ref``, draft-07 ignores it (the reference resolves against the INHERITED base URI)
      while 2020-12 honours it, so the same ``$ref`` can resolve to a DIFFERENT schema after
      the relabel. And in any subschema, 2019-09 redefined ``$id`` from "change the base URI
      within this document" to "declare an EMBEDDED, independent schema resource". Either way
      the relabel can silently retarget a reference — a wrong-schema hazard, not a
      stricter-or-looser one, which is why a root-level ``$id`` (plain resource identity, the
      same in both dialects) is the only form left alone — and then only without a NON-EMPTY
      fragment, since draft-07's plain-name anchor form (``".../tool#thing"``) is invalid
      under 2020-12, where that role moved to ``$anchor`` (``_id_has_legacy_fragment``).
    * ``$anchor``/``$dynamicAnchor``/``$vocabulary`` anywhere. All postdate draft-07, so it
      ignores them as unknown keywords — meaning their VALUE is never syntax-checked and they
      name nothing. After the relabel 2020-12 constrains their syntax (``"bad anchor"`` is a
      valid unknown keyword under draft-07 and an invalid anchor under 2020-12; ``$vocabulary``
      must be an object), so a strict client goes on refusing the tool — and the anchors also
      begin participating in reference resolution, which can retarget a ``$ref``. Same
      wrong-schema family as ``$id``, which is why they're checked beside it.
    * A DEPRECATED-BUT-RETAINED name whose value wouldn't survive meta-validation.
      ``$recursiveAnchor``/``$recursiveRef`` have no evaluation behavior under 2020-12 (it
      superseded them), so their mere presence is harmless and normalizing is the right call —
      but 2020-12's root meta-schema still lists both and constrains their shape, so
      ``{"$recursiveAnchor": true}`` is a valid draft-07 schema (unknown keyword) and an
      invalid 2020-12 one. Checked by VALUE, not by presence.
    * ``minContains``/``maxContains``, but only when they'd actually bite: 2020-12 gives them
      no effect without a sibling ``contains``, so a bare ``{"minContains": 0}`` is inert in
      both dialects and portable. With a ``contains`` present the relabel switches on a bound
      draft-07 ignored (over-enforcement) — left under draft-07.
    * A keyword 2020-12 knows and draft-07 doesn't, carrying a VALUE 2020-12's meta-schema
      rejects (``_POST_DRAFT_07_VALUE_SHAPES`` — ``{"contentSchema": 7}``, ``{"$defs": "x"}``,
      ``{"deprecated": "yes"}``, ``{"minContains": -1}``, ``{"$recursiveAnchor": true}``).
      draft-07 never inspects an unknown keyword's value, so the wrong shape costs nothing
      until the relabel makes the name meaningful — then the schema is meta-invalid and the
      strict client refuses it over THAT instead. A swapped complaint, not the promised fix.
    * A ``$ref`` whose TARGET this walk can't vouch for. Clean siblings aren't enough: a
      reference makes an arbitrary JSON Pointer target load-bearing as a schema, and that
      target may sit somewhere nothing else inspects (``{"$ref": "#/default", "default":
      {"dependencies": …}}`` — a real draft-07 constraint that 2020-12 would silently drop).
      Only ``#/$defs/…`` and ``#/definitions/…`` are trusted, because those containers are
      walked unconditionally whether or not anything points at them; every other target is
      unverifiable and stays under draft-07. Deliberately NOT a JSON Pointer resolver — see
      ``_ref_targets_a_walked_container``.

    Checked recursively — any of these can be nested arbitrarily deep — but ONLY through
    positions the JSON Schema grammar actually declares as sub-schemas
    (`_SCHEMA_KEYWORDS`/`_SCHEMA_LIST_KEYWORDS`/`_SCHEMA_NAME_MAP_KEYWORDS`). A naive
    "recurse into every dict value" walk would descend into a `properties` map and mistake a
    PROPERTY NAME that happens to read `dependencies` for the keyword itself (review on #124),
    both missing real matches hidden behind other keywords this function doesn't yet know
    about and reporting one that isn't there.

    Past `_MAX_SCHEMA_DEPTH` the answer is "incompatible" rather than a `RecursionError`. An
    upstream is untrusted input, and a deeply nested schema is shallow enough to decode as JSON
    long before this walk would blow the interpreter stack — so without the bound, turning the
    toggle on would let one pathological tool take `tools/list` down for the WHOLE server
    (#124 review). Failing to the safe answer keeps that schema under draft-07, which is
    exactly what this guard does for every other case it can't clear.
    """
    if not isinstance(schema, dict):
        return False
    if depth >= _MAX_SCHEMA_DEPTH:
        return True
    # A REMOVED-OR-CHANGED draft-07 construct: tuple-form `items`, and `dependencies` (which
    # 2020-12's root meta-schema still accepts as deprecated, so this is about lost SEMANTICS
    # rather than meta-validity). `dependencies` is exempt beside a `$ref`, where draft-07 was
    # already ignoring it and there is no semantic left to lose — the `$ref` sibling rules below
    # take over from there.
    if isinstance(schema.get("items"), list) or (
        "dependencies" in schema and "$ref" not in schema
    ):
        return True
    return (
        _activates_a_dormant_assertion(schema)
        or _shifts_reference_resolution(schema, is_root=is_root)
        or _has_non_portable_value(schema)
        or _has_incompatible_child(schema, depth + 1)
    )


def represents(tool: Tool, upstream: str) -> bool:
    """Whether ``tool`` is the upstream tool named ``upstream``: by the identity a rename
    stamps in its ``_meta``, or, unrenamed, by its own name."""
    stamped = (tool.meta or {}).get(UPSTREAM_META_KEY)
    return stamped == {"name": upstream} if stamped else tool.name == upstream


class _ToolTransform(ToolTransform):
    """FastMCP's ``ToolTransform`` with the gaps that matter to elevation closed.

    Elevation must be faithful: an operator relabelling a tool is changing its NAME and
    DESCRIPTION, and nothing else may move as a side effect.

    * **The upstream definition survives.** ``TransformedTool.from_tool`` (FastMCP 3.4.4)
      rebuilds the tool and drops the client-visible fields in ``_CARRIED_FIELDS`` — an
      upstream ``icons`` would vanish, and an ``execution`` declaring MCP task support
      (``taskSupport: required``) would too, so clients would issue an ordinary call the
      tool rejects — through even a description-only edit. ``ToolTransformConfig.meta``
      likewise REPLACES rather than merges, which would evict the upstream's own ``_meta``
      (vendor extensions, presentation hints) from every renamed tool.

    * **A rename never takes a name that's already taken.** FastMCP maps the target name
      back to the rename's source unconditionally. That silently misroutes in both
      directions: with a live tool of the target's name, the rename shadows it (calls to it
      reach the wrong tool); with the source GONE upstream, the target resolves to nothing,
      so a real tool is advertised by ``tools/list`` and then refused on call. Neither is
      reachable through the UI's own collision check, which only sees the tool list as it
      was BEFORE the change — an override written straight to the API, or an upstream that
      later adds a tool of that name, lands in exactly this state. So the rule is enforced
      here, against the live list: a rename applies only when nothing else answers to its
      target, and otherwise goes inert, leaving both tools reachable under their own names
      (the UI still flags the collision so the operator can resolve it).

    * **Identity can't be spoofed.** ``UPSTREAM_META_KEY`` means "the elevator renamed this
      tool, and here is its real name". An upstream that sets that key itself would hand the
      UI a false identity to key policy off — the operator would disable one row and a
      different tool would stay exposed. The key is stripped from every upstream tool, so
      only this transform can ever put it there.

    * **A draft-07 schema dialect can be normalized — but never mis-declared, and never
      guessed at for a dialect this bridge doesn't know.** ``normalize_schema_dialect``
      rewrites a tool's ``$schema`` (parameters/output schema) from EXACTLY draft-07 to
      2020-12, independent of the hide/rename policy above — a server whose SDK hardcodes
      draft-07 (issue #123) would otherwise have every tool refused by a strict client,
      whether or not the operator has touched its name or description. Two things stop
      that rewrite: a schema using a construct whose MEANING changed across the two
      dialects (see ``_has_incompatible_draft07_construct`` — tuple-form ``items``,
      ``dependencies``, an asserting ``$ref`` sibling, or a keyword like
      ``unevaluatedProperties`` that draft-07 ignores and 2020-12 enforces) is left under
      draft-07 instead, since relabeling only the pointer there would silently invalidate a
      constraint, drop one, or start enforcing one that was never active; and a schema
      declaring any OTHER dialect (draft-04, draft-06, a custom URI, a malformed non-string
      value) is left untouched entirely, since this bridge only catalogues draft-07's
      specific incompatibilities.
    """

    def __init__(
        self,
        transforms: dict[str, ToolTransformConfig],
        *,
        normalize_schema_dialect: bool = False,
        aliases: dict[str, str] | None = None,
    ) -> None:
        # Own the reverse map rather than inheriting it: a HIDDEN tool exposes no name, so
        # it must not reserve one. FastMCP's constructor reserves a target for every entry
        # and raises on a duplicate, which made "hide `b`, rename `a` to `b`" — a
        # combination the UI and API both accept — a ValueError at proxy build, i.e. a
        # bridge that crash-loops and takes the server offline.
        #
        # Only REAL renames are recorded. Mapping an un-renamed tool to itself (FastMCP
        # does this) is not merely redundant: a key that carries labels but no rename would
        # overwrite an earlier entry claiming the same name, and since entries arrive
        # sorted, `a`->`x` alongside a description-only `x` lost its mapping. `list_tools`
        # would still advertise the renamed `x` while `get_tool("x")` looked for a native
        # `x` that doesn't exist — advertised and uncallable, the exact split this class
        # exists to prevent.
        self._transforms = transforms
        self._normalize_schema_dialect = normalize_schema_dialect
        # alias -> the UPSTREAM name of the tool it calls (see get_tool).
        self._aliases = dict(aliases or {})
        self._name_reverse = {}
        for source, config in transforms.items():
            if not config.enabled or not config.name or config.name == source:
                continue
            self._name_reverse[config.name] = source

    @staticmethod
    def _normalized_schema(schema: dict | None) -> dict | None:
        """Rewrite ``schema``'s ``$schema`` to 2020-12, if — and only if — it declares
        EXACTLY draft-07 (``_DRAFT_07_SCHEMA_URIS``) and doesn't use a construct the
        dialect bump alone would silently mis-declare (see
        ``_has_incompatible_draft07_construct``). Absent, already 2020-12, or any OTHER
        dialect (draft-04, draft-06, a custom URI, …) is left exactly as declared — this
        function only knows draft-07's specific incompatibilities, so normalizing a
        dialect it hasn't catalogued would be a guess, not a fix. Returns the input
        unchanged (same object) otherwise, so callers can cheaply tell whether anything
        actually moved."""
        if not isinstance(schema, dict):
            return schema
        dialect = schema.get("$schema")
        # A malformed upstream schema can declare `$schema` as a list/dict/etc — `in` against
        # the frozenset would raise `TypeError: unhashable type` for those, taking tools/list
        # down for the whole server; an unrecognized SHAPE is just another dialect we don't
        # touch, same as an unrecognized STRING (#124 review).
        if not isinstance(dialect, str) or dialect not in _DRAFT_07_SCHEMA_URIS:
            return schema
        if _has_incompatible_draft07_construct(schema):
            return schema
        return {**schema, "$schema": _SCHEMA_DIALECT_2020_12}

    def _scrub(self, tool: Tool) -> Tool:
        """Drop our reserved identity key, and — when enabled — normalize the schema
        dialect, on an upstream tool (see the class docstring)."""
        meta = tool.meta or {}
        update: dict = {}
        if UPSTREAM_META_KEY in meta:
            update["meta"] = {k: v for k, v in meta.items() if k != UPSTREAM_META_KEY}
        if self._normalize_schema_dialect:
            parameters = self._normalized_schema(tool.parameters)
            if parameters is not tool.parameters:
                update["parameters"] = parameters
            output_schema = self._normalized_schema(tool.output_schema)
            if output_schema is not tool.output_schema:
                update["output_schema"] = output_schema
        return tool.model_copy(update=update) if update else tool

    def _hides(self, name: str) -> bool:
        config = self._transforms.get(name)
        return config is not None and not config.enabled

    def _renames_to(self, name: str) -> str | None:
        """The name this tool would be renamed to, or None if it isn't renamed."""
        config = self._transforms.get(name)
        target = config.name if config is not None else None
        return target if target and target != name else None

    def _apply(self, source: Tool, config: ToolTransformConfig, *, rename: bool) -> Tool:
        """Relabel ``source`` in place of transforming it.

        ``ToolTransformConfig.apply`` REBUILDS the tool, and the rebuild isn't faithful: it
        drops ``icons`` and ``execution``, replaces rather than merges ``_meta``, and — worst
        — regenerates the input schema and the forwarding closure from it, so a tool with an
        open-ended schema ends up rejecting every argument it is handed, valid ones included.
        None of that machinery is needed here: this transform never rewrites arguments, only
        labels. Copying the source tool with new labels keeps its schema, its metadata and
        its dispatch exactly as the upstream declared them, by construction rather than by
        restoring fields one at a time as they're discovered missing.
        """
        update: dict = {}
        if rename and config.name:
            update["name"] = config.name
            # Carry the pre-rename identity (see the class docstring).
            update["meta"] = {**(source.meta or {}), UPSTREAM_META_KEY: {"name": source.name}}
        if config.description:
            update["description"] = config.description
        return source.model_copy(update=update) if update else source

    async def list_tools(self, tools: Sequence[Tool]) -> Sequence[Tool]:
        sources = [self._scrub(tool) for tool in tools]
        # A hidden tool answers to no name, so it doesn't hold one against a rename.
        taken = {tool.name for tool in sources if not self._hides(tool.name)}
        result = []
        for source in sources:
            if self._hides(source.name):
                continue  # hidden: absent from discovery
            config = self._transforms.get(source.name)
            if config is None:
                result.append(source)
                continue
            target = self._renames_to(source.name)
            result.append(self._apply(source, config, rename=target is not None and target not in taken))
        return result

    async def _resolve_native(
        self, direct: Tool, name: str, call_next, version
    ) -> Tool | None:
        """Resolve ``name`` as the tool that natively carries it, under its OWN policy."""
        if self._hides(name):
            return None  # hidden tools are refused, not just unlisted
        source = self._scrub(direct)
        config = self._transforms.get(name)
        if config is None:
            return source
        target = self._renames_to(name)
        if target is not None:
            other = await call_next(target, version=version)
            if other is None or self._hides(target):
                return None  # renamed away: this name is dead
            # Rename refused because the target is taken — the tool keeps its own name,
            # but the rest of its policy (hiding, description) still applies.
            return self._apply(source, config, rename=False)
        return self._apply(source, config, rename=True)

    async def get_tool(self, name: str, call_next, *, version=None) -> Tool | None:
        tool = await self._get_tool(name, call_next, version=version)
        source = self._aliases.get(name)
        if tool is not None or source is None:
            return tool
        # An alias: an extra name that calls its tool but is never listed. It applies only
        # when nothing else answers to the name (a live tool of that name, or a rename onto
        # it, wins, as above), and resolves the tool exactly as clients see it listed,
        # under its rename or its own name. What answers there must BE the source: another
        # tool renamed onto a hidden or vanished source's name is not it.
        if self._hides(source):
            return None
        for candidate in (self._renames_to(source), source):
            if candidate is None:
                continue
            found = await self._get_tool(candidate, call_next, version=version)
            if found is not None and represents(found, source):
                return found
        return None

    async def _get_tool(self, name: str, call_next, *, version=None) -> Tool | None:
        # Whoever natively answers to this name wins it — that settles the misrouting
        # cases (a rename shadowing a live tool, and a stale rename stranding one).
        direct = await call_next(name, version=version)
        original_name = self._name_reverse.get(name, name)

        if original_name != name:  # `name` is some tool's rename target
            if direct is None or self._hides(name):
                # The name is free (or its owner is hidden), so the rename may take it —
                # provided its source is actually there.
                source = await call_next(original_name, version=version)
                if source is not None:
                    return self._apply(
                        self._scrub(source), self._transforms[original_name], rename=True
                    )
                if direct is None:
                    return None
                # Stale rename. The name reverts to the tool that carries it — under that
                # tool's own policy, so a HIDDEN one stays refused rather than leaking.
            else:
                pass  # taken by a live tool: the rename doesn't apply
        elif direct is None:
            return None
        return await self._resolve_native(direct, name, call_next, version)


def _tool_transform(spec: dict) -> ToolTransform:
    """The single place per-tool policy is applied to what this bridge serves.

    Two operator controls, one mechanism:

    * ``disabled_tools`` (issue #105) — names hidden from clients, because a passthrough
      server often ships internal-only tools that just waste the model's context.
    * ``tool_overrides`` (issue #112) — a rename and/or a replacement description, keyed by
      the UPSTREAM tool name, because a server the operator can't rebuild (a closed-source
      paid endpoint, say) may expose names and descriptions models handle badly.

    Both ride FastMCP's own ``ToolTransform`` rather than hand-rolled middleware, so the
    library owns the semantics: a disabled tool drops out of ``tools/list`` AND is refused on
    call with the same ``Unknown tool`` error an unregistered one raises (so a client holding
    a stale list can't still invoke it), and a renamed tool answers to its NEW name only —
    the upstream name stops resolving, exactly as if the server had been rebuilt.

    Applying it here covers all three exposed surfaces at once, because they all resolve
    tools through this same FastMCP instance: the Streamable-HTTP ``tools/list`` +
    ``tools/call``, the REST/OpenAPI routes (which list tools over an in-memory client, so
    the routes themselves are generated from the overridden names), and the group hub
    (which proxies this bridge's ``/mcp`` over HTTP).

    Both are part of the launch spec (``config_hash``), so a change restarts the bridge and
    rebuilds this transform — the control plane's tool-discovery probe then caches exactly
    what clients see, and the UI maps those names back to their upstream keys via the same
    overrides it holds in the DB row.

    A third, orthogonal control also rides this transform: ``normalize_schema_dialect``
    (issue #123) rewrites a legacy ``$schema`` dialect declaration on every tool's
    parameters/output schema to 2020-12, regardless of whether that tool carries any
    hide/rename policy — see ``_ToolTransform._scrub``.

    Always returns a transform, even with an empty policy: ``_ToolTransform`` also strips our
    reserved identity key from upstream tools, and a server can forge that key whether or not
    anyone has set a policy on it. A key naming a tool the upstream doesn't (or no longer)
    exposes is a no-op — including when its rename target matches a real upstream tool.
    """
    disabled = set(spec.get("disabled_tools") or [])
    overrides: dict = spec.get("tool_overrides") or {}
    configs: dict[str, ToolTransformConfig] = {}
    for tool in sorted(disabled | set(overrides)):
        override = overrides.get(tool) or {}
        # Only pass fields the operator actually set: ToolTransformConfig applies
        # `enabled` only when explicitly provided, and an unset name/description means
        # "keep the upstream's".
        fields: dict = {k: override[k] for k in ("name", "description") if override.get(k)}
        if fields.get("name"):
            # Stamp the upstream name into the tool's `_meta` so identity survives the
            # rename. The control plane caches it (see supervisor.unit.tool_summary) and the
            # UI keys its rows off it — inferring identity by reversing the rename map is
            # lossy, because an exposed name is not unique: a stale override key whose
            # target later matches a real upstream tool would silently re-identify that
            # tool, and edits would then be staged against the wrong one.
            fields["meta"] = {UPSTREAM_META_KEY: {"name": tool}}
        if tool in disabled:
            # Hiding wins over renaming: a tool that's both is simply gone, under either name.
            fields["enabled"] = False
        if fields:
            configs[tool] = ToolTransformConfig(**fields)
    aliases = {
        alias: tool
        for tool, override in overrides.items()
        for alias in (override or {}).get("aliases") or ()
    }
    return _ToolTransform(
        configs,
        normalize_schema_dialect=bool(spec.get("normalize_schema_dialect")),
        aliases=aliases,
    )


def _build_transport(spec: dict):
    """Pick the upstream transport from the spec's ``transport`` discriminator.

    ``stdio`` (the default) spawns the local command; ``streamable-http`` / ``sse``
    front an already-remote MCP URL. For the remote kinds ``command`` is the URL and
    ``env`` is the upstream HTTP headers — so they are NOT merged into ``os.environ``
    (that merge is only meaningful for a real child process). When ``oauth`` is set the
    upstream authenticates via an OAuth token (auto-refreshed) instead of static headers.
    """
    kind = spec.get("transport") or "stdio"
    oauth = spec.get("oauth")
    auth = _build_oauth_auth(oauth) if oauth else None
    headers = dict(spec.get("env") or {})
    if oauth:
        # OAuth owns the Authorization header. Drop any static one left over from a
        # Headers→OAuth switch: when there's no/expired OAuth token (startup, post-
        # disconnect, lapsed refresh) the auth object adds no bearer, and a stale static
        # token would otherwise still authenticate the upstream despite the UI saying
        # the server needs to re-authenticate.
        headers = {k: v for k, v in headers.items() if k.strip().lower() != "authorization"}
    if kind in ("streamable-http", "http"):
        return StreamableHttpTransport(url=spec["command"], headers=headers, auth=auth)
    if kind == "sse":
        return SSETransport(url=spec["command"], headers=headers, auth=auth)
    return _SharedStdioTransport(
        command=spec["command"],
        args=list(spec.get("args") or []),
        env=_child_env(spec),
        cwd=spec.get("cwd") or None,
        serialize_client_requests=bool(spec.get("serialize_client_requests")),
        attach_stderr_on_error=bool(spec.get("attach_stderr_on_error")),
        secret_values=_secret_values(spec),
    )


def _secret_values(spec: dict) -> list[str]:
    """The plaintext of the server's sealed env values (``secret_env_keys``), longest
    first so a value containing another is hidden whole. Every non-empty one, however
    short: the attached block goes to callers, and a sealed value is secret at any length
    (a one-character one makes the block harder to read, never leaks)."""
    env = spec.get("env") or {}
    values = {
        str(env[key])
        for key in spec.get("secret_env_keys") or []
        if key in env and str(env[key])
    }
    return sorted(values, key=len, reverse=True)


def build_proxy(spec: dict) -> FastMCP:
    """Build the FastMCP proxy that fronts one upstream MCP server.

    The upstream — a local stdio process or a remote HTTP/SSE URL, per
    :func:`_build_transport` — is wrapped in a ``ProxyClient`` carrying our tolerant
    roots handler (see :func:`_forward_roots`) and a handshake-once guard for a
    kept-alive stdio child (see :class:`_HandshakeOnceProxyClient`); all other advanced
    forwarding and the fresh-client-per-request isolation keep FastMCP's proxy defaults.
    A stdio child's server-initiated messages are routed by :class:`_StdioRouting`
    instead, one request at a time when ``serialize_client_requests`` is set (ignored for
    a remote upstream, whose per-request sessions already know their caller).
    """
    if spec.get("transport") == "openapi":
        # No MCP upstream: the tools ARE the API's operations, translated in-process from its
        # OpenAPI document (app.bridge.openapi). The same policy transform as below still
        # applies, so hidden/renamed tools reach every surface exactly as for a proxy.
        from app.bridge import openapi

        server = openapi.build_server(spec)
        server.add_transform(_tool_transform(spec))
        return server
    if spec.get("transport") == "graphql":
        # Same idea for a GraphQL API: its query and mutation fields are the tools,
        # built in-process from its schema (app.bridge.graphql).
        from app.bridge import graphql

        server = graphql.build_server(spec)
        server.add_transform(_tool_transform(spec))
        return server
    transport = _build_transport(spec)
    # Wrap the transport in a ProxyClient ourselves so we can install a roots
    # handler that tolerates clients without roots support (see _forward_roots), and
    # handshake a shared stdio session only once (see _HandshakeOnceProxyClient).
    # Everything else — sampling, elicitation, logging, progress forwarding, and
    # the fresh-client-per-request isolation — keeps FastMCP's proxy defaults.
    # The outer proxy already authenticated the caller. Forwarding its headers from
    # this bridge to a remote MCP server would disclose bearer/OAuth credentials to
    # that upstream. Static headers and upstream OAuth live on the transport itself.
    # The one exception is the built-in server, whose upstream is the control plane
    # itself and must authorize each call as the caller (app.runners.builtin).
    from fastmcp.skills import SkillsClientExtension

    client = _HandshakeOnceProxyClient(
        transport,
        extensions=[SkillsClientExtension()],
        roots=_forward_roots,
        mode="auto",
        forward_incoming_headers=bool(spec.get("forward_authorization")),
    )
    # Only the built-in server carries instructions (app.runners.builtin).
    extra = {"instructions": spec["instructions"]} if spec.get("instructions") else {}
    from app.bridge.tasks import TaskRelay, request_state_security

    # A discovery failure from this single upstream must propagate to the Library.
    proxy = create_proxy(
        client, name=spec.get("name") or "mcpelevator-proxy",
        provider_error_strategy="raise", request_state_security=request_state_security(), **extra,
    )
    if isinstance(transport, StreamableHttpTransport) and not spec.get("forward_authorization"):
        proxy.add_extension(TaskRelay(_CURRENT_TURN.get))
    if revision := spec.get("publication_revision"):
        from app.bridge.published_jobs import ComparisonScope, PublicationReviews, PublishedTasks

        proxy.add_middleware(ComparisonScope(proxy, revision))
        proxy.add_extension(PublishedTasks(_CURRENT_TURN.get))
        proxy.add_middleware(PublicationReviews(proxy, "compare_runs" in (spec.get("disabled_tools") or ())))
    # Skills and ordinary requests must attach to the kept-alive stdio child with
    # the same connection options, including those applied by the proxy factory.
    proxy.add_extension(DirectSkills(proxy.client_factory))
    proxy.add_middleware(SkillDiscovery(proxy.client_factory))
    # Apply the operator's per-tool policy (hidden tools, renames, descriptions) to every
    # surface (MCP list/call, REST, group hub) — they all resolve tools through this
    # proxy. See _tool_transform.
    # Always installed, even with no policy configured: besides applying the operator's
    # overrides, the transform strips our reserved identity key from upstream tools, and a
    # server can forge that key whether or not anyone has set a policy on it.
    proxy.add_transform(_tool_transform(spec))
    if not isinstance(transport, _SharedStdioTransport):
        # Per-request upstream sessions: a modern caller's requests run as turns, so what
        # the upstream asks still reaches it (see _Turn).
        proxy.add_middleware(_ModernTurns())
    elif transport.routing.serialize:
        proxy.add_middleware(_SerializeClientRequests(transport.routing))
    return proxy


# --- REST/OpenAPI surface (rest_openapi exposure) -----------------------------


def _rest_envelope(result) -> dict:
    """The stable REST response body for one tool call. MCP semantics are mirrored:
    ``is_error`` carries the tool's own failure (HTTP stays 200, like MCP's 200 +
    isError), ``structured_content`` is the tool's structured output when declared,
    and ``content`` is the raw MCP content blocks for everything else."""
    return {
        "is_error": bool(result.is_error),
        "content": [block.model_dump(mode="json") for block in result.content or []],
        "structured_content": result.structured_content,
    }


def _openapi_document(tools, name: str) -> dict:
    """An OpenAPI 3.1 document for the tool routes, generated from the live tool
    list so it always matches what the upstream currently serves. The relative
    ``servers`` url ("../") resolves against the document's own retrieval URL —
    ``…/s/<slug>/rest/openapi.json`` → ``…/s/<slug>`` — so the doc is correct
    behind the proxy without the bridge knowing its public slug or base URL."""
    paths: dict = {}
    for tool in tools:
        responses: dict = {
            "200": {
                "description": (
                    "Tool result envelope. `is_error` mirrors MCP's isError: the tool "
                    "itself failed but the call transported fine."
                ),
                "content": {
                    "application/json": {
                        "schema": {
                            "type": "object",
                            "properties": {
                                "is_error": {"type": "boolean"},
                                "content": {"type": "array", "items": {"type": "object"}},
                                "structured_content": {
                                    **(tool.output_schema or {}),
                                    "description": "Structured tool output (null unless the tool declares an outputSchema).",
                                },
                            },
                        }
                    }
                },
            }
        }
        paths[f"/rest/{tool.name}"] = {
            "post": {
                "operationId": tool.name,
                "summary": (tool.description or tool.name).strip().splitlines()[0][:120],
                "description": tool.description or "",
                "requestBody": {
                    "required": True,
                    "content": {
                        "application/json": {
                            "schema": tool.input_schema or {"type": "object"}
                        }
                    },
                },
                "responses": responses,
            }
        }
    return {
        "openapi": "3.1.0",
        "info": {"title": name, "version": "1.0.0"},
        "servers": [{"url": "../"}],
        "paths": paths,
    }


def build_rest_routes(proxy: FastMCP, spec: dict) -> list:
    """Starlette routes for the REST surface, backed by in-memory client sessions
    against the same proxy the MCP surface serves — so each REST call gets the
    identical fresh-upstream-session semantics as an MCP request."""
    from starlette.responses import JSONResponse
    from starlette.routing import Route

    name = spec.get("name") or "mcpelevator-proxy"

    async def openapi(request):
        async with Client(proxy) as client:
            tools = await client.list_tools()
        return JSONResponse(_openapi_document(tools, name))

    async def index(request):
        async with Client(proxy) as client:
            tools = await client.list_tools()
        return JSONResponse(
            {
                "tools": [
                    {"name": t.name, "description": t.description or "", "path": f"rest/{t.name}"}
                    for t in tools
                ],
                "openapi": "rest/openapi.json",
            }
        )

    async def call(request):
        tool = request.path_params["tool"]
        body = await request.body()
        if body:
            try:
                arguments = json.loads(body)
            except ValueError:
                return JSONResponse({"detail": "request body must be JSON"}, status_code=400)
            if not isinstance(arguments, dict):
                return JSONResponse(
                    {"detail": "request body must be a JSON object of tool arguments"},
                    status_code=400,
                )
        else:
            arguments = {}
        async with Client(proxy) as client:
            known = {t.name for t in await client.list_tools()}
            if tool not in known:
                return JSONResponse({"detail": f"unknown tool {tool!r}"}, status_code=404)
            result = await client.call_tool(tool, arguments, raise_on_error=False)
        return JSONResponse(_rest_envelope(result))

    return [
        Route("/rest", index, methods=["GET"]),
        Route("/rest/openapi.json", openapi, methods=["GET"]),
        Route("/rest/{tool}", call, methods=["POST"]),
    ]


def build_app(spec: dict, proxy: FastMCP):
    """The bridge's ASGI app: the Streamable-HTTP MCP surface at ``/mcp``, plus the
    REST routes when the server's ``rest_openapi`` exposure is on."""
    app = proxy.http_app(path="/mcp")
    if spec.get("server_id"):
        from app.plugins import serving_policy

        serving_policy.install(app, proxy, spec, UPSTREAM_META_KEY)
    if spec.get("rest_openapi"):
        # Static REST paths first; the {tool} route is POST-only so it can't shadow
        # the GET routes anyway, but explicit ordering keeps intent obvious.
        app.router.routes.extend(build_rest_routes(proxy, spec))
    return app


def main() -> None:
    """Entry point: read the ProcessSpec + port from the environment and serve."""
    spec = json.loads(os.environ["MCPE_BRIDGE_SPEC"])
    if server_id := os.environ.get("MCPE_BRIDGE_SERVER_ID"):
        spec["server_id"] = server_id
        spec["config_hash"] = os.environ["MCPE_BRIDGE_CONFIG_HASH"]
    if spec.get("document_on_stdin"):  # a stored OpenAPI document / GraphQL schema
        spec["document"] = sys.stdin.buffer.read()
    host = os.environ.get("MCPE_BRIDGE_HOST", "127.0.0.1")
    port = int(os.environ["MCPE_BRIDGE_PORT"])
    fd = os.environ.get("MCPE_BRIDGE_FD")
    bind = {"fd": int(fd)} if fd else {}

    # MCPE_DEBUG reaches bridges through the inherited environment (see app.debug).
    from app import debug, logconfig

    # A caller hanging up mid-POST is logged by the SDK as a failure with a traceback.
    logconfig.quiet_client_disconnects()

    level = "info"
    if debug.enabled():
        # The root's scrubbed handler writes upstream logs too; a handler of their
        # own here would print each line twice.
        debug.configure_logging(keep=False)
        _UPSTREAM_LOG.setLevel(logging.DEBUG)
        level = "trace"  # uvicorn also logs every ASGI message at this level
    else:
        # The upstream's log notifications land here when no client may have them (see
        # _StdioRouting); stderr is captured with the server's own output.
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(levelname)s upstream: %(message)s"))
        _UPSTREAM_LOG.addHandler(handler)
        _UPSTREAM_LOG.setLevel(logging.INFO)

    if spec.get("transport") == "openapi":
        from app.bridge.openapi import DocumentError

        try:
            proxy = build_proxy(spec)
        except DocumentError as exc:
            # A bad document is an operator fix (URL, auth, format), not a crash: one line
            # in the server's log says which, instead of a traceback burying it.
            raise SystemExit(f"openapi: {exc}") from None
    elif spec.get("transport") == "graphql":
        from app.bridge.graphql import SchemaError

        try:
            proxy = build_proxy(spec)
        except SchemaError as exc:
            raise SystemExit(f"graphql: {exc}") from None
    else:
        proxy = build_proxy(spec)
    if spec.get("rest_openapi") or spec.get("server_id"):
        # Compose MCP + REST into one app; run uvicorn directly (http_app carries
        # the session-manager lifespan, which uvicorn executes).
        import uvicorn

        app = build_app(spec, proxy)
        if debug.enabled():
            app = debug.TraceMiddleware(app)
        uvicorn.run(app, host=host, port=port, log_level=level, **bind,
                    **debug.uvicorn_logging())
    elif debug.enabled():
        import uvicorn

        uvicorn.run(debug.TraceMiddleware(build_app(spec, proxy)), host=host, port=port,
                    log_level=level, **bind, **debug.uvicorn_logging())
    else:
        # run() handles uvicorn + the Streamable HTTP session-manager lifespan for us.
        proxy.run(transport="http", host=host, port=port, show_banner=False,
                  uvicorn_config=bind)


if __name__ == "__main__":
    main()
