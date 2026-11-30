"""Gateway adapter for the selected published notebook's revision Events."""

import asyncio
import json
import re
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timezone

import httpx
from mcp.shared.inbound import (
    InboundLadderRejection,
    classify_inbound_request,
    decode_header_value,
    find_duplicated_routing_header,
)
from mcp_types import JSONRPCRequest
from mcp_types.version import MODERN_PROTOCOL_VERSIONS
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session, select
from starlette._utils import get_route_path
from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse, Response, StreamingResponse

from app.auth.bearer import VERIFIED_DATA_BEARER
from app.db import get_engine, repo
from app.db.models import Token
from app.groups import registry
from app.plugins.blueprints import approved_packages
from app.plugins.notebook_revisions import EVENTS_DISPATCH, REVISION_PATTERN, TOOL, RevisionReceipts, revision_uri
from app.plugins.publication import server_revision, unavailable_pins
from app.plugins.serving_policy import visible_tools

EXTENSION = "io.modelcontextprotocol/events"
EVENT = "notebook.revised"
DESCRIPTOR = {
    "name": EVENT,
    "description": "An observed change to the published notebook's source revision",
    "delivery": ["poll", "push"],
    "inputSchema": {"type": "object", "additionalProperties": False},
    "payloadSchema": {
        "type": "object",
        "properties": {"revision": {"type": "string", "pattern": REVISION_PATTERN}},
        "required": ["revision"],
        "additionalProperties": False,
    },
}
METHODS = {"events/list", "events/poll", "events/stream"}
MAX_BYTES = 64 * 1024
MAX_REQUEST_BYTES = 16 * 1024
MAX_READERS = 16
MAX_ACTIVE = 4
POLL_MS = 1000


class NotebookEvents:
    def __init__(self, app, slug):
        self.app = app
        self.slug = slug
        self.receipts = OrderedDict()
        self.pending = {}
        self.latest = None
        self.streams = 0

    def _mounted_target(self, db, app, group):
        server = repo.get_server_by_slug(db, self.slug)
        if server is None or not server.enabled or not server.mcp_http:
            return None
        unit = app.state.supervisor.unit(server.id)
        if (
            unit is None or unit.state != "running" or unit.proc is None
            or unit.proc.returncode is not None or unit.config_hash != server.config_hash
        ):
            return None
        if group is not None and (
            server.id not in (registry.resolve(db, group) or ())
            or not app.state.groups.mounts_process(group, self.slug, server.id, unit.proc)
        ):
            return None
        return server, unit

    def binding(self, app, group):
        with Session(get_engine()) as db:
            target = self._mounted_target(db, app, group)
            if target is None:
                return None
            server, unit = target
            publication = server_revision(db, server)
            if (
                publication is None
                or not (publication.plan.get("procedure") or {}).get("comparison")
                or unavailable_pins(publication.pins, approved_packages(db))
                or not any(
                    tool.get("upstream_name", tool["name"]) == TOOL
                    for tool in visible_tools(db, server, unit.tools)
                )
            ):
                return None
            return server.id, server.owner_generation, publication.id, unit.proc

    def _check_current_delivery(self, app, group, binding, caller):
        # The normal route has already verified this credential. Its token row and
        # registry membership must still exist at one short, non-yielding decision
        # point after the slower approval lookup. Activation state lives on this loop.
        try:
            with Session(get_engine()) as db:
                connection = db.connection()
                connection.exec_driver_sql("PRAGMA busy_timeout = 50")
                connection.exec_driver_sql("BEGIN")
                if db.exec(select(Token.id).where(Token.id == caller)).first() is None:
                    raise RevisionUnavailable()
                target = self._mounted_target(db, app, group)
                if target is None:
                    raise RevisionUnavailable()
                server, unit = target
                if (server.id, server.owner_generation, server.command, unit.proc) != binding:
                    raise RevisionUnavailable()
        except SQLAlchemyError:
            raise RevisionUnavailable(503) from None

    async def active_binding(self, app, group):
        try:
            async with asyncio.timeout(3):
                return await asyncio.to_thread(self.binding, app, group)
        except TimeoutError:
            raise RevisionUnavailable(503) from None

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "POST":
            return await self.app(scope, receive, send)
        headers = Headers(scope=scope)
        method = headers.get("mcp-method")
        if (
            headers.get("mcp-protocol-version") not in MODERN_PROTOCOL_VERSIONS
            or method not in METHODS | {"server/discover"}
        ):
            return await self.app(scope, receive, send)
        route = get_route_path(scope)
        group = None
        if route != f"/s/{self.slug}/mcp":
            parts = route.split("/")
            if len(parts) != 4 or parts[1] != "g" or parts[3] != "mcp":
                return await self.app(scope, receive, send)
            group = parts[2]
        forwarded = dict(scope)
        if method == "server/discover":
            return await self._advertise(forwarded, receive, send, group)

        async def dispatch(request):
            return await self._event_request(request, scope, route, group, method)

        # Only the existing HTTP routes call this, after their normal auth gate.
        forwarded[EVENTS_DISPATCH] = dispatch
        return await self.app(forwarded, receive, send)

    async def _event_request(self, request, root_scope, route, group, method):
        body = bytearray()
        try:
            async with asyncio.timeout(5):
                async for chunk in request.stream():
                    if len(body) + len(chunk) > MAX_REQUEST_BYTES:
                        return _error(None, -32600, "Events request too large", status=413)
                    body.extend(chunk)
        except TimeoutError:
            return _error(None, -32600, "Events request body timed out", status=408)
        try:
            envelope = JSONRPCRequest.model_validate_json(body)
        except ValidationError:
            return _error(None, -32600, "Invalid Events request", status=400)
        caller = request.scope.get(VERIFIED_DATA_BEARER)
        try:
            binding = await self.active_binding(request.app, group) if caller else None
        except RevisionUnavailable as exc:
            return _error(envelope.id, exc.code, "Notebook observer temporarily unavailable", status=exc.status)
        if binding is None:
            return _error(envelope.id, -32601, "Method not found", status=404)
        if find_duplicated_routing_header(request.headers.items()):
            return _error(envelope.id, -32020, "Duplicate MCP routing header", status=400)
        route_info = classify_inbound_request(envelope.model_dump(), headers=request.headers)
        if isinstance(route_info, InboundLadderRejection):
            return _error(envelope.id, route_info.code, route_info.message, status=400, data=route_info.data)
        params = envelope.params or {}
        if method == "events/list":
            return _result(envelope.id, {"events": [DESCRIPTOR]})
        name = params.get("name")
        if decode_header_value(request.headers.get("mcp-name")) != name:
            return _error(envelope.id, -32020, "Mcp-Name does not match the event name", status=400)
        if name != EVENT:
            return _error(envelope.id, -32023, "Unknown event")
        cursor = params.get("cursor")
        max_age_ms = params.get("maxAgeMs")
        heartbeat_ms = params.get("heartbeatMs", 5000)
        max_events = params.get("maxEvents", 10)
        if (
            params.get("arguments", {}) != {}
            or (cursor is not None and (not isinstance(cursor, str) or len(cursor) > 64))
            or (max_age_ms is not None and (type(max_age_ms) is not int or max_age_ms < 0))
            or type(heartbeat_ms) is not int or heartbeat_ms <= 0
            or type(max_events) is not int or not 1 <= max_events <= 100
        ):
            return _error(envelope.id, -32602, "Invalid Events arguments")

        if method == "events/stream" and self.streams >= MAX_ACTIVE:
            return _error(envelope.id, -32025, "Too many notebook event streams", status=429)
        audience = (caller, route, binding)
        try:
            window = await self._observe(request, root_scope, group, audience, cursor, max_age_ms)
        except RevisionUnavailable as exc:
            return _error(envelope.id, exc.code, "Notebook revision unavailable",
                          status=exc.status, headers=exc.headers)
        except ValueError as exc:
            return _error(envelope.id, -32602, str(exc))
        if method == "events/stream":
            if self.streams >= MAX_ACTIVE:
                return _error(envelope.id, -32025, "Too many notebook event streams", status=429)
            self.streams += 1
            return _Stream(
                self._push(request, root_scope, group, audience, envelope.id, window,
                           cursor, max_age_ms, min(30000, max(5000, heartbeat_ms))),
                owner=self,
            )
        next_cursor, truncated, entries = window
        page = entries[:max_events]
        return _result(envelope.id, {
            "events": [_occurrence(entry) for entry in page],
            "cursor": page[-1][0] if page else next_cursor,
            "truncated": truncated,
            "hasMore": len(page) < len(entries),
            "nextPollMs": POLL_MS,
        })

    async def _observe(self, request, scope, group, audience, cursor, max_age_ms):
        caller, _, binding = audience
        try:
            sample = await self._current_sample(request, scope, group, binding, caller)
        except RevisionUnavailable as exc:
            # Another reader may have started the shared read before losing access.
            # Only this waiter's fresh authorization can terminate its subscription.
            await self._reauthorize(request, scope, group, binding, caller)
            if exc.revoked:
                raise RevisionUnavailable(503) from None
            raise
        await self._reauthorize(request, scope, group, binding, caller)

        receipts = self.receipts.pop(audience, None)
        if receipts is None:
            receipts = RevisionReceipts()
        self.receipts[audience] = receipts
        if len(self.receipts) > MAX_READERS:
            self.receipts.popitem(last=False)
        receipts.observe(sample.revision, sample.observed_at, sample.finished)
        return receipts.since(cursor, datetime.now(timezone.utc), max_age_ms)

    async def _current_sample(self, request, scope, group, binding, caller):
        sample = self.latest
        if (
            sample is not None and sample.binding == binding
            and asyncio.get_running_loop().time() - sample.finished < POLL_MS / 1000
        ):
            return sample
        pending = self.pending.get(binding)
        if pending is None:
            if len(self.pending) >= MAX_ACTIVE:
                raise RevisionUnavailable(429)
            pending = asyncio.create_task(self._sample(request, scope, group, binding, caller))
            self.pending[binding] = pending

            def finished(task):
                self.pending.pop(binding, None)
                if not task.cancelled():
                    task.exception()  # a disconnected waiter may leave this as the only consumer

            pending.add_done_callback(finished)
        return await asyncio.shield(pending)

    async def _sample(self, request, scope, group, binding, caller):
        if await self.active_binding(request.app, group) != binding:
            raise RevisionUnavailable()
        revision = await self._read_revision(request, scope, group, binding, caller)
        sample = _Sample(binding, revision, datetime.now(timezone.utc), asyncio.get_running_loop().time())
        self.latest = sample
        return sample

    async def _push(self, request, scope, group, audience, identifier, window,
                    cursor, max_age_ms, heartbeat_ms):
        meta = {"io.modelcontextprotocol/subscriptionId": identifier}
        caller, _, binding = audience

        def note(kind, params):
            return _frame({"jsonrpc": "2.0", "method": f"notifications/events/{kind}",
                           "params": {**params, "_meta": meta}})

        initial = True
        loop = asyncio.get_running_loop()
        heartbeat = loop.time() + heartbeat_ms / 1000
        backoff_ms = POLL_MS
        while True:
            try:
                if window is None:
                    window = await self._observe(request, scope, group, audience, cursor, max_age_ms)
                next_cursor, truncated, entries = window
                if initial or truncated:
                    active_cursor = next_cursor
                    if entries:
                        epoch, _, position = entries[0][0].partition(":")
                        active_cursor = f"{epoch}:{int(position) - 1}"
                    await self._reauthorize(request, scope, group, binding, caller)
                    yield note("active", {
                        "cursor": active_cursor, "truncated": truncated, "heartbeatMs": heartbeat_ms,
                    })
                    cursor = active_cursor
                    initial = False
                    heartbeat = loop.time() + heartbeat_ms / 1000
                for entry in entries:
                    await self._reauthorize(request, scope, group, binding, caller)
                    yield note("event", _occurrence(entry))
                    cursor = entry[0]
                    heartbeat = loop.time() + heartbeat_ms / 1000
                cursor = next_cursor
                if loop.time() >= heartbeat:
                    await self._reauthorize(request, scope, group, binding, caller)
                    yield note("heartbeat", {"cursor": cursor})
                    heartbeat = loop.time() + heartbeat_ms / 1000
                backoff_ms = POLL_MS
                await asyncio.sleep(POLL_MS / 1000)
            except RevisionUnavailable as exc:
                if exc.revoked:
                    yield note("terminated", {
                        "error": {"code": -32024, "message": "Forbidden", "data": {"reason": "Access revoked"}},
                    })
                    yield _frame({"jsonrpc": "2.0", "id": identifier,
                                  "result": {"resultType": "complete", "_meta": meta}})
                    return
                yield note("error", {
                    "error": {"code": exc.code, "message": "Notebook observation temporarily unavailable",
                              "data": {"retryAfterMs": backoff_ms}},
                })
                await asyncio.sleep(backoff_ms / 1000)
                backoff_ms = min(backoff_ms * 2, heartbeat_ms)
            window = None

    async def _reauthorize(self, request, scope, group, binding, caller):
        # A private callback through the same routes reruns Host/Origin, bearer and
        # account checks without starting an MCP request or touching the notebook.
        async def authorized(_request):
            return Response(status_code=204)

        response, credential = await self._route(request, scope, dispatch=authorized)
        self._check_route_response(response, credential, caller)
        if await self.active_binding(request.app, group) != binding:
            raise RevisionUnavailable()
        self._check_current_delivery(request.app, group, binding, caller)

    async def _read_revision(self, request, scope, group, binding, caller):
        uri = revision_uri(binding[2], slug=self.slug if group is not None else None)
        response, credential = await self._route(request, scope, uri=uri)
        self._check_route_response(response, credential, caller)
        if await self.active_binding(request.app, group) != binding:
            raise RevisionUnavailable()

        try:
            if response.headers.get("content-type", "").startswith("text/event-stream"):
                frames = (
                    json.loads(line[5:]) for line in response.text.splitlines()
                    if line.startswith("data:") and line[5:].strip()
                )
                payload = next(frame for frame in frames if frame.get("id") == 1)
            else:
                payload = response.json()
            (content,) = payload["result"]["contents"]
            revision = json.loads(content["text"])["revision"]
            if isinstance(revision, str) and re.fullmatch(REVISION_PATTERN, revision):
                return revision
        except (KeyError, TypeError, ValueError, StopIteration):
            pass
        raise RevisionUnavailable(503)

    @staticmethod
    def _check_route_response(response, credential, caller):
        if not response.is_success:
            challenge = response.headers.get("www-authenticate")
            headers = {"WWW-Authenticate": challenge} if challenge else None
            raise RevisionUnavailable(response.status_code, headers)
        if credential != caller:
            raise RevisionUnavailable()

    async def _route(self, request, scope, *, uri=None, dispatch=None):
        # Resource samples are ordinary MCP reads under the requesting credential.
        # Authorization-only callbacks also use the actual gateway route.
        dispatched = dict(scope)
        dispatched.pop(VERIFIED_DATA_BEARER, None)
        if dispatch is not None:
            dispatched[EVENTS_DISPATCH] = dispatch

        async def delegate(inner, receive, send):
            size = 0

            async def bounded_send(message):
                nonlocal size
                size += len(message.get("body", b""))
                if size > MAX_BYTES:
                    raise RevisionUnavailable(503)
                await send(message)

            dispatched["headers"] = inner["headers"]
            await self.app(dispatched, receive, bounded_send)

        version = request.headers["mcp-protocol-version"]
        replaced = {"accept", "content-type", "content-length", "last-event-id", "transfer-encoding"}
        headers = {
            key: value for key, value in request.headers.items()
            if key not in replaced and not key.startswith("mcp-")
        }
        headers.update({"accept": "application/json, text/event-stream", "mcp-protocol-version": version})
        payload = None
        if uri is not None:
            headers.update({"mcp-method": "resources/read", "mcp-name": uri})
            payload = {
                "jsonrpc": "2.0", "id": 1, "method": "resources/read", "params": {
                    "uri": uri, "_meta": {
                        "io.modelcontextprotocol/protocolVersion": version,
                        "io.modelcontextprotocol/clientInfo": {"name": "mcpelevator", "version": "1"},
                        "io.modelcontextprotocol/clientCapabilities": {},
                    },
                },
            }
        try:
            async with asyncio.timeout(8), httpx.AsyncClient(
                transport=httpx.ASGITransport(app=delegate), base_url="http://mcpelevator",
                headers=headers,
            ) as client:
                response = await client.post("/", json=payload)
        except (TimeoutError, httpx.HTTPError):
            raise RevisionUnavailable(503) from None
        return response, dispatched.get(VERIFIED_DATA_BEARER)

    async def _advertise(self, scope, receive, send, group):
        start = None
        body = bytearray()

        async def announce(message):
            nonlocal start
            if message["type"] == "http.response.start":
                content_type = Headers(raw=message.get("headers", [])).get("content-type", "")
                if message["status"] == 200 and content_type.startswith("application/json"):
                    start = message
                    return
            elif message["type"] == "http.response.body" and start is not None:
                more = message.get("more_body", False)
                chunk = message.get("body", b"")
                if len(body) + len(chunk) > MAX_BYTES:
                    await send(start)
                    start = None
                    if body:
                        await send({"type": "http.response.body", "body": bytes(body), "more_body": True})
                    return await send(message)
                body.extend(chunk)
                if more:
                    return
                payload = bytes(body)
                if scope.get(VERIFIED_DATA_BEARER):
                    try:
                        response = json.loads(payload)
                        capabilities = response["result"]["capabilities"]
                        extensions = capabilities.get("extensions", {})
                    except (KeyError, ValueError, TypeError, AttributeError):
                        extensions = None
                    eligible = False
                    if isinstance(extensions, dict):
                        try:
                            eligible = await self.active_binding(scope["app"], group) is not None
                        except RevisionUnavailable:
                            pass
                    if eligible:
                        capabilities["extensions"] = {**extensions, EXTENSION: {}}
                        payload = json.dumps(response, separators=(",", ":")).encode()
                        headers = MutableHeaders(scope=start)
                        headers["cache-control"] = "no-store"
                        if "content-length" in headers:
                            headers["content-length"] = str(len(payload))
                await send(start)
                start = None
                await send({**message, "body": payload})
                return
            await send(message)

        await self.app(scope, receive, announce)


@dataclass(frozen=True)
class _Sample:
    binding: tuple
    revision: str
    observed_at: datetime
    finished: float


class _Stream(StreamingResponse):
    def __init__(self, content, *, owner):
        super().__init__(content, media_type="text/event-stream",
                         headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
        self.owner = owner

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.owner.streams -= 1


class RevisionUnavailable(Exception):
    def __init__(self, status=403, headers=None):
        self.status = status
        self.headers = headers
        self.revoked = status in (401, 403, 404)
        self.code = {401: -32024, 403: -32024, 404: -32024, 429: -32025}.get(status, -32603)


def _occurrence(entry):
    identifier, observed, revision = entry
    return {"eventId": identifier, "name": EVENT, "timestamp": observed.isoformat(),
            "data": {"revision": revision}, "cursor": identifier}


def _frame(payload):
    return f"event: message\ndata: {json.dumps(payload, separators=(',', ':'))}\n\n"


def _result(identifier, result):
    return JSONResponse({
        "jsonrpc": "2.0", "id": identifier, "result": {"resultType": "complete", **result},
    })


def _error(identifier, code, message, *, status=200, headers=None, data=None):
    error = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return JSONResponse({"jsonrpc": "2.0", "id": identifier, "error": error},
                        status_code=status, headers=headers)
